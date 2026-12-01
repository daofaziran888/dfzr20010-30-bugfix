# 体育赛事编排调度服务

赛程主管、裁判组和代表队通过调度服务管理比赛项目、场次编排、成绩录入和排名计算，确保每个赛项的赛程不冲突、成绩可溯源。

运行 `make setup` 安装依赖，`make run` 启动服务。OpenAPI 规范位于 `/openapi.json`，交互式接口文档位于 `/docs`。运行 `make test` 检查服务契约。

```sh
curl http://127.0.0.1:8000/api/health
curl -X POST http://127.0.0.1:8000/api/dispatch/jobs -H 'Content-Type: application/json' -d '{"reference":"RADIO-017","message":"发送排期"}'
curl -X POST http://127.0.0.1:8000/api/dispatch/claim -H 'Content-Type: application/json' -d '{"worker":"node-01"}'
curl http://127.0.0.1:8000/api/dispatch/jobs
```

用领取响应中的 `id` 与 `token` 向 `POST /api/dispatch/jobs/{id}/ack` 发送完成回执。租约有效期为 60 秒。重复投递相同编号及内容会返回原记录，编号冲突或租约失效返回 HTTP 409。数据保存在 `backend/runtime/`。`POST /api/intake/{模块}` 按各模块的字段契约登记资料。

场地时段按区间重叠判定：日期级预留（如 `2026-09-01`）在收窄前覆盖整个自然日，同日具体时分（如 `2026-09-01 10:00`）与之冲突，隔日的同名场地申请互不影响。已确认的整日占用可由原批准人经 `POST /api/match_slot/{id}/actions` 提交 `{"action":"收窄占用","remark":"2026-09-01 08:00-09:00"}` 缩小到具体时段，释放其余空位；旧占用范围保留在记录的 `占用历史` 中可回查，重复提交同一收窄返回原记录。场地详情与列表附带 `占用回执`（已确认场次真实锁住的时段）和 `剩余空位`（`可用时段` 扣除占用后的空档）。
