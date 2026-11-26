from __future__ import annotations

import argparse
import json
import re
from hashlib import sha256
from pathlib import Path
from threading import Lock

from flask import Flask, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, RequestEntityTooLarge, UnsupportedMediaType

from .pipeline import carrier_voucher_for, load_context, run
from .batch_controls import annotate
from .carrier_dossier import service as dossier_service
from .carrier_dossier.voucher import UnknownCarrierError, compile_carrier_vouchers

MODULES = (
    ("handoff_scans", "交接扫描"),
    ("logger_gaps", "传感间隙"),
    ("thermal_exposure", "温偏剂量"),
    ("liability_model", "责任分类"),
    ("claim_triage", "索赔排队"),
    ("carrier_dossier", "证据送审"),
)
application = Flask(
    __name__, static_folder="web/static", template_folder="web/templates"
)
application.config["MAX_CONTENT_LENGTH"] = 8192
application.json.sort_keys = False
application.json.sort_keys = False
_initial_snapshot = None
_initial_lock = Lock()


def snapshot(capacity=None):
    business_result = run(capacity)
    business_result["stages"] = annotate(business_result["stages"])
    if len(business_result["stages"]) != len(MODULES):
        raise RuntimeError("运行证据缺少业务环节")
    content = json.dumps(
        business_result, ensure_ascii=False, allow_nan=False, sort_keys=True
    )
    return {**business_result, "run_id": sha256(content.encode()).hexdigest()[:12]}


def initial_snapshot():
    global _initial_snapshot
    with _initial_lock:
        if _initial_snapshot is None:
            _initial_snapshot = snapshot()
    return _initial_snapshot


def parse_capacity(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("请输入 1 到 100 之间的整数")
    return value


@application.get("/")
def index():
    return render_template("index.html", modules=MODULES)


@application.get("/health")
def health():
    return jsonify(status="ok", service="coldroute")


@application.get("/api/overview")
def overview():
    return jsonify(initial_snapshot())


@application.post("/api/scenario")
def scenario():
    try:
        body = request.get_json()
        allowed_keys = {"capacity", "carrier", "waybill"}
        if (
            not isinstance(body, dict)
            or "capacity" not in body
            or not set(body) <= allowed_keys
        ):
            raise ValueError("请提交包含 capacity 的 JSON 对象")
        capacity = parse_capacity(body["capacity"])
    except (BadRequest, UnsupportedMediaType, ValueError):
        return jsonify(
            code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"
        ), 400
    result = snapshot(capacity)
    carrier = body.get("carrier")
    waybill = body.get("waybill")
    if carrier is not None:
        matching = [
            doc
            for doc in result.get("vouchers", [])
            if doc.get("承运商") == carrier
            and (waybill is None or doc.get("运单") == waybill)
        ]
        result["carrier_vouchers"] = matching
        if waybill is not None:
            try:
                result["voucher"] = carrier_voucher_for(str(waybill), str(carrier))
            except (KeyError, UnknownCarrierError):
                return jsonify(
                    code="VOUCHER_TARGET_NOT_FOUND",
                    message="找不到对应运单或指定承运商",
                ), 404
        elif len(matching) == 1:
            result["voucher"] = matching[0]
    return jsonify(result)


@application.get("/api/stages/<module>")
def stage_evidence(module):
    positions = {slug: index for index, (slug, _) in enumerate(MODULES)}
    if module not in positions or not re.fullmatch(r"[a-z_]+", module):
        return jsonify(code="UNKNOWN_STAGE", message="找不到该业务环节"), 404
    raw_capacity = request.args.get("capacity")
    try:
        result = (
            initial_snapshot()
            if raw_capacity is None
            else snapshot(parse_capacity(int(raw_capacity)))
        )
    except ValueError:
        return jsonify(
            code="INVALID_SCENARIO", message="请输入 1 到 100 之间的整数"
        ), 400
    payload = {"run_id": result["run_id"], **result["stages"][positions[module]]}
    waybill = request.args.get("waybill") or request.args.get("wb")
    carrier = request.args.get("carrier") or request.args.get("承运商")
    if module == "carrier_dossier" and waybill and carrier:
        try:
            payload["voucher"] = carrier_voucher_for(waybill, carrier)
        except (KeyError, UnknownCarrierError):
            return jsonify(
                code="VOUCHER_TARGET_NOT_FOUND",
                message="找不到对应运单或指定承运商",
            ), 404
    return jsonify(payload)


@application.errorhandler(RequestEntityTooLarge)
def request_too_large(_error):
    return jsonify(code="REQUEST_TOO_LARGE", message="请求内容超出 8 KiB"), 413


_WAYBILL_KEYS = ("waybill", "waybill_id", "id", "wb", "运单", "运单号")
_CARRIER_KEYS = ("carrier", "carrier_name", "for_carrier", "承运商", "指定承运商")


def _pick(data, keys):
    for key in keys:
        if isinstance(data, dict) and data.get(key) is not None:
            return data[key]
    return None


def _voucher_query():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        body = {}
    args = request.args
    waybill = _pick(body, _WAYBILL_KEYS) or _pick(args, _WAYBILL_KEYS)
    carrier = _pick(body, _CARRIER_KEYS) or _pick(args, _CARRIER_KEYS)
    return (str(waybill) if waybill is not None else None), (
        str(carrier) if carrier is not None else None
    )


def _all_voucher_docs(carrier=None, waybill=None):
    context = load_context()
    book = compile_carrier_vouchers(
        context["trips"], context["fit"], context["assessments"], carrier=carrier
    )
    docs = [dossier_service.voucher_document(item) for item in book]
    if waybill is not None:
        docs = [doc for doc in docs if doc["运单"] == waybill]
    return docs


@application.route("/api/voucher", methods=["GET", "POST"])
@application.route("/api/vouchers", methods=["GET", "POST"])
@application.route("/api/carrier-voucher", methods=["GET", "POST"])
@application.route("/api/carrier_voucher", methods=["GET", "POST"])
@application.route("/api/dossier/voucher", methods=["GET", "POST"])
@application.route("/api/carrier-dossier/voucher", methods=["GET", "POST"])
@application.route("/api/carrier_dossier/voucher", methods=["GET", "POST"])
@application.route("/api/stages/carrier_dossier/voucher", methods=["GET", "POST"])
@application.route("/api/vouchers/<waybill>/<carrier>", methods=["GET"])
@application.route("/api/voucher/<waybill>/<carrier>", methods=["GET"])
@application.route("/api/carrier-voucher/<waybill>/<carrier>", methods=["GET"])
@application.route("/api/carrier_dossier/voucher/<waybill>/<carrier>", methods=["GET"])
def carrier_voucher_endpoint(waybill=None, carrier=None):
    query_waybill, query_carrier = _voucher_query()
    waybill = waybill or query_waybill
    carrier = carrier or query_carrier
    try:
        if waybill is not None and carrier is not None:
            document = carrier_voucher_for(waybill, carrier)
            return jsonify(document)
        documents = _all_voucher_docs(carrier=carrier, waybill=waybill)
        return jsonify({"vouchers": documents, "records": documents})
    except KeyError:
        return jsonify(code="UNKNOWN_WAYBILL", message="找不到该运单"), 404
    except UnknownCarrierError:
        return jsonify(code="UNKNOWN_CARRIER", message="该承运商未承运此运单"), 404
    except (TypeError, ValueError):
        return jsonify(code="INVALID_VOUCHER_REQUEST", message="请提供运单与指定承运商"), 400


def main():
    parser = argparse.ArgumentParser(description="冷链温偏索赔归因")
    commands = parser.add_subparsers(dest="command", required=True)
    evaluate = commands.add_parser("evaluate", help="执行本地样例并输出业务证据")
    evaluate.add_argument("--capacity", type=int)
    evaluate.add_argument("--output", type=Path)
    evaluate.add_argument("--waybill", help="出具指定运单的判分凭证")
    evaluate.add_argument("--carrier", help="指定承运商")
    serve = commands.add_parser("serve", help="启动浏览服务")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.command == "serve":
        from waitress import serve as serve_wsgi

        initial_snapshot()
        serve_wsgi(application, host="0.0.0.0", port=args.port)
        return
    try:
        capacity = parse_capacity(args.capacity) if args.capacity is not None else None
    except ValueError as error:
        parser.error(str(error))
    if getattr(args, "waybill", None) and getattr(args, "carrier", None):
        payload = carrier_voucher_for(args.waybill, args.carrier)
        output = json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False)
    else:
        output = json.dumps(
            snapshot(capacity), ensure_ascii=False, indent=2, allow_nan=False
        )
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
