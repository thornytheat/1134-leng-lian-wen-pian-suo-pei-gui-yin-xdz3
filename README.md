# 冷链温偏索赔归因

面向冷链理赔的本地工作台。内置业务样例覆盖冷链运单温偏分类、接驳归因与索赔复核。样例采用确定性构造，适合复现实验和核查边界行为。

## 启动

```sh
docker compose up --build -d
```

打开 `http://127.0.0.1:18213/` 查看索赔复核队列。左侧六个入口可展开运行证据。调整「理赔复核时段（档）」，点击「重算索赔」比较处置结果。结束后执行 `docker compose down --remove-orphans`。

## 独立业务模块

- 交接扫描 `handoff_scans`
- 传感间隙 `logger_gaps`
- 温偏剂量 `thermal_exposure`
- 责任分类 `liability_model`
- 索赔排队 `claim_triage`
- 证据送审 `carrier_dossier`

## 查看运行结果

- `GET /api/overview` 返回默认运行及其指纹。
- `POST /api/scenario` 接收 `{"capacity": 3}`。入口接受 1–100 的整数，应用样例时使用该业务额度。
- `GET /api/stages/carrier_dossier` 查看该环节的独立证据，支持 `?capacity=3`。

```sh
docker compose exec -T app python -m coldroute.delivery evaluate --capacity 3
docker compose exec -T app pytest -q
```

## 承运商赔付判分凭证

在索赔工作台点击「重算索赔」时，会从证据送审结果为每个「运单 × 承运商」生成判分凭证；也可指定承运商单独获取：

```sh
curl -s "http://127.0.0.1:18213/api/voucher/CL-3403/%E6%BB%A8%E6%B8%AF%E5%86%B7%E9%93%BE"
curl -s -X POST http://127.0.0.1:18213/api/voucher \
  -H 'Content-Type: application/json' \
  -d '{"waybill":"CL-3403","carrier":"滨港冷链"}'
python -m coldroute.delivery evaluate --waybill CL-3403 --carrier 滨港冷链
```

出具规则（实现见 `src/coldroute/carrier_dossier/voucher.py`）：

- 四维温偏特征只用指定承运商自己的承运段重算；本方盲区时长仍留在应覆盖时长分母中（覆盖率 `< 0.72` 为本方拒评）。
- 整票因缺证或分布外（距离 `> 3.2`）被拒评时，即使本方段可评分也不给概率。
- 整票校准概率与本方段校准概率，只有在**未取整原值逐位相等**时才出具可复现概率；本方拒评或原值不一致一律出具「待复核」凭证。
- 凭证只含本方承运段、本方特征与冻结模型参数，可由 `reproduce_probability` 独立复算；不含他方读数/特征，也不含历史结案样本。内部整票判分保持不变。


数据和模型约定见 [业务契约](docs/SPEC.md)。模块、例外规则与验证入口见 [业务深度](docs/DEPTH.md)。
