@echo off
chcp 65001 >nul

echo.
echo [已弃用] 图片识别现在由 DeepSeek 原生读图完成，不再需要本地服务。
echo.
echo   - 旧的 PaddleOCR (Docker) 与 Ollama 已不再被机器人调用，相关本地模型已删除
echo   - 请确认 .env 中已配置 DEEPSEEK_API_KEY
echo   - VISION_MODEL 使用 deepseek-flash（即 DeepSeek-V4.1-Flash，原生读图）
echo.
echo 如需检查当前状态，可在 QQ 中发送 /vision status
echo 如确实想手动启动旧的本地服务，请参考 infra\vision\README.md
echo.
if not defined UNNAMEKO_NO_PAUSE pause
exit /b 0
