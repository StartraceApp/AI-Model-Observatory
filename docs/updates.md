# 星鉴 · GitHub 更新与发布

## 安装后的更新

打开设置中的「应用更新」，选择是否自动更新。开关默认关闭。打开后，后台启动时和运行期间每隔约 12 小时联系一次 [项目的 GitHub Releases](https://github.com/StartraceApp/AI-Model-Observatory/releases)。也可以点「检查更新」，在升级前查看发布说明。软件不会发送聊天、模型检测结果或本地数据库，不会发起模型请求。退出后台时暂停自动检查。

仓库迁至 `StartraceApp` 后，更新检查和下载使用新地址。为兼容旧版，发行清单的 `repository` 字段和本地更新设置仍沿用原标识，无需手动修改。

- **Windows 发行包**须完整解压，保留根目录里的 `startrace-release.json`，使用 `Install-AMO.cmd` 安装并通过本安装的后台服务升级。启用自动更新代表允许从上述仓库安装通过校验的新版并重启星鉴后台。界面已有标签页可刷新载入新版。旧的桌面 Codex 会话无需强制退出。
- **开发目录**带有 Git 元数据或缺少发行清单时，只检查版本和提示，不写入程序目录。独立的更新设置按本机安装目录保存，切换安装不会继承自动安装权限。
- **私有仓库**需要获得读取权限并通过 [GitHub CLI](https://cli.github.com/manual/gh_api) 登录，使用与后台相同的 Windows 账号。星鉴只调用 CLI，不读取其凭据文件。公开仓库还可以直接通过 GitHub API 获取更新。网络不通或无权限会明确提示，不会改用代理站或其他仓库。

## 安装保护

只选择严格符合 `v主版.次版.修订版` 的较新正式版本，跳过草稿、预发布及源码压缩包。当前在最新 50 个发行记录中按数字版本排序。下载前重新核对资产 ID、字节数和 GitHub 给出的 SHA-256，随后复核压缩包路径、体积、清单、每个文件的摘要及版本号。摘要校验依赖 GitHub 和发布账号的可信度，发布者可为仓库开启[不可变发行版](https://docs.github.com/en/code-security/how-tos/secure-your-supply-chain/secure-your-dependencies/verifying-the-integrity-of-a-release)以加强保护。

自动升级保留现有路径、虚拟环境、用户数据库、指纹样本和监控设置。遇到本地编辑、同名未管理文件、依赖变化或数据库迁移时，停止自动覆盖并提示单独安装。程序变更前备份旧文件到安装目录下的 `.startrace-backups`。升级只重启对应星鉴后台，核验版本、健康接口和首页。普通写入或启动失败时尝试恢复旧文件并重启旧版本。断电或强制结束更新器时，保留备份并核对文件后再启动。

## 为灰测模型发布新版本

1. 按[题包维护说明](gray-lab.md)添加新版本 JSON。保留往期题目，指定目标型号并核对引用来源。在源码的 `scripts/package_observatory.py` 的 `amo/gray_packs` 文件清单中登记新文件。测试时对新老型号使用同一套题，分开记录调题集和盲测集。
2. 将 `amo/__init__.py`、`pyproject.toml` 与 `uv.lock` 里的星鉴应用版本同步提高。例如下一次小改可以发布 `0.2.1`。在已装开发依赖的源码目录构建两个前端后，执行以下命令。

~~~powershell
.\.venv\Scripts\python.exe -B -m pytest -q tests
.\.venv\Scripts\python.exe -I -B -X utf8 scripts\package_observatory.py --check
.\.venv\Scripts\python.exe -I -B -X utf8 scripts\package_observatory.py
~~~

3. 脚本在项目旁的 `AMO-Research/release-windows` 下生成独立的版本目录。它仅收录审核过的程序和题包，不会自动上传。确认需要发布后，在 GitHub Releases 创建与应用版本对应的正式标签（例如 `v0.2.1`），上传同一次构建的 `Startrace-Windows-v0.2.1.zip` 与 `.zip.sha256`。说明新题适合的模型、试验条件及尚未验证的差异。不要把测试版冒充正式版。
4. 复核 GitHub 上[发行资产](https://docs.github.com/en/rest/releases/assets)的文件名、大小和 SHA-256。请在独立的上一版本安装上测试自动更新、旧题保留、回执与通知。仅发布源码或打标签不会触发自动安装。
