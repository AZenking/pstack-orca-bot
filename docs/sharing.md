# 分享者指南

## 建立一个干净的分享 Bot

1. 在 Orca 新建专门用于分发的空白 Bot，建议命名 Pstack Community。不要在个人日常 Bot 上直接分享。
2. 使用 `python3 -B manage.py export --out "$HOME/pstack-share-template"` 导出两个入口文件到全新目录，然后只把它们放到专用 Bot 的对应位置。此目录是模板，不是可直接导入的 Orca 链接。
3. 在 Orca 的分享界面检查用途、SOUL.md 和 pstack-orca 这一个 Skill。取消记忆、其他项目 Skill、工具、定时任务、事件及账号集成。确认预览里没有私人信息和内部地址。不要复制原 Bot 的 bot.json、memory、工作目录、.pstack-local 或任何连接凭据。
4. 填写下方安装说明，检查后再创建链接。也可以直接把完整 ZIP 与 Orca 链接一起交给接收者。更新能力包时单独提供新版本，旧链接不代表用户本地已升级。
5. 在另一台设备或干净账号导入后验证入口、安装、只读对话和自有测试工程。确认没有继承分享者的数据，再按授权验证可选功能。

## 推荐填写的安装说明

> 此链接包含 Pstack 引导指令。导入后发送「初始化 Pstack」，核对 https://github.com/AZenking/pstack-orca-bot 和提交号后确认安装，使用你自己的模型和项目。无需提供密钥。BrowserQA、Jenkins、巡检均为可选项。

## 制作离线包

在仓库根目录运行 `python3 -B package_release.py`。生成 dist/pstack-orca-bot.zip 和校验值。打包仅收录清单内的公开文件。不要对实际 Bot 工作目录执行通用压缩。公开发布前请确认自有代码的授权范围，并保留上游许可。需要修改运行文件时，审查差异并更新 bundle.json 中对应文件的 SHA-256，再执行 verify 和完整测试。

修改 manage.py 后，先更新引导 Skill 中固定的安装器 SHA-256，再更新 bundle.json 并重新导出。旧链接不会自动获得新版引导。
