# 安装、初始化与启动

[快速开始](../../../../README.md#快速开始)要求首次使用时先运行 `scripts/setup.ps1` 或 `scripts/setup.sh`，日常入口是 `scripts/start.ps1` 或 `scripts/start.sh`。按[验证入口](../SKILL.md)隔离运行 `konden.web` 时，核对本机页面无需登录、空模型配置自动进入[首次选模](model-settings.md)。直接启动模块未覆盖安装脚本。

`run.py` 只验证本机回环地址。`konden/web.py` 的局域网登录需要另外指定 `--host` 和可信测试网络，HTTPS 还需 `--https` 指向包含证书和私钥的 PEM 文件。单独核对远端登录和安全上下文下的听写，证据中不保留密码或私钥。
