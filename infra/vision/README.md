# QQ 图片识别（已改为云端原生读图）

图片识别现在直接调用 DeepSeek 多模态接口，由 `deepseek-flash` 原生读图，
**本机不再需要任何视觉服务**。

原来的两个本地服务已废弃，保留在本目录仅为历史参考：

- ~~PaddleOCR（Docker，`127.0.0.1:8088`）~~
- ~~Ollama + `qwen3-vl:2b`（`127.0.0.1:11434`）~~

## 现在的用法

只需在 `.env` 中确认：

```dotenv
DEEPSEEK_API_KEY=sk-xxx
VISION_MODEL=deepseek-flash
```

图片会以 `image_url` 数据块直接发给接口，识别结果按图片哈希缓存到
`qq_sessions/vision_cache.db`，归一化后的副本放在 `qq_workspace/vision_cache/images/`。

注意：`deepseek-flash` 就是 **DeepSeek-V4.1-Flash**，原生支持图片输入（上下文 1M）。
旧名 `deepseek-v4-flash` / `deepseek-v4-flash-vision-exp` 已退役，只是被临时路由到 V4.1 Flash。
`deepseek-v4-pro` 读不了图，不要用它做读图模型（该名字将于 2026-09-14 起也路由到 V4.1 Flash）。

## QQ 中的触发方式

- 发送图片并 `@机器人`，或同时说“看看这张图 / 识图 / 图里是什么”。
- 回复一条带图片的消息，再 `@机器人` 或说“看看”。
- 跑团进行中，发给机器人的图片会自动识别。
- `/vision status` 查看读图模型、接口和缓存状态。

同一轮最多分析 `VISION_MAX_IMAGES` 张（默认 3），识别结果只注入当前一轮，
长期聊天记录只保存“附带图片”标记，避免上下文持续膨胀。

## 如果仍想跑旧的本地服务

`compose.yaml` 与 `paddleocr/` 未删除，仍可手动启动以供其他用途，但机器人已经不会调用它们：

```powershell
docker compose -f infra/vision/compose.yaml up -d
docker compose -f infra/vision/compose.yaml down
```

不要添加 `--volumes`，否则会删除已下载的 OCR 模型缓存。
