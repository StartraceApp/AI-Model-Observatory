# 在 WSL Ubuntu 中运行 AMO

从 Ubuntu 终端进入项目目录。此处的脚本复用已构建的网页和扩展。当前电脑可直接使用已安装的 Linux 环境。若 Windows 服务已在使用 18765，单独启动 WSL 测试实例时先选择另一个空闲端口，例如在下述命令之前执行 export AMO_PORT=28765。

~~~bash
cd /mnt/c/Users/admin/Projects/AI-Model-Observatory
bash amo.sh doctor
bash amo.sh start
bash amo.sh pair
bash amo.sh status
~~~

在 Windows 浏览器打开 status 给出的回环地址，输入终端显示的一次性配对码。配对码五分钟内有效。Chrome 或 Edge 扩展需要单独配对。当前扩展固定访问 127.0.0.1 的 18765 端口。要让它使用 Ubuntu 实例，请确保该端口只由所选实例占用。备用端口适用于独立 Dashboard 和 CLI 验证。

## 首次安装与升级

~~~bash
bash amo.sh install
bash amo.sh install --dev
bash amo.sh test -q
~~~

第一行安装运行依赖。开发环境可直接从第二行开始。更新源码后再次执行所需安装命令。可选 --semantic 安装本地语义推理依赖，--experiments 安装扩展训练依赖。语义模型由用户另行在本地提供。安装阶段会下载工具与软件包。服务启动阶段直接使用已安装的环境。

- 安装脚本读取项目 uv.lock 并校验依赖哈希。优先使用 Linux 下可用的 uv，缺失时通过系统 python3 从 PyPI 下载并按固定哈希校验 uv 0.13.1 的 x86_64 或 aarch64 wheel。uv 将托管的 Python 3.12 放进 AMO 专用目录，Ubuntu 的默认解释器继续由发行版管理。[uv 安装机制](https://docs.astral.sh/uv/concepts/python-versions/) · [固定版本](https://pypi.org/project/uv/0.13.1/)
- 默认运行目录为 ~/.local/share/amo-wsl，内含 venv、python、cache、downloads。设置 AMO_WSL_ENV 可指定独立的 Linux 绝对路径。AMO_HOME 默认为该目录下的 data。数据库、日志和运行状态均按 AMO_HOME 隔离。启动、配对、备份与停止使用相同环境变量。多实例同时运行时各自指定独立目录和端口。
- 已有托管解释器或 Linux 虚拟环境，且 downloads 中有匹配锁文件哈希的完整平台 wheel 时，可运行 bash amo.sh install --offline。首次安装若系统也缺少 uv，需要同时缓存上述固定版本的 uv wheel。当前机器已缓存基本运行和开发依赖。
- 若源码检出缺少 web/dist/index.html，先在正常负责前端构建的一侧分别进入 web 和 extension，运行 pnpm install --frozen-lockfile 和 pnpm run build。独立 Linux 构建应在 Linux 文件系统的单独检出中进行。Windows 与 Ubuntu 共用项目时，直接复用 Windows 的 dist 文件。Linux 启动脚本只使用自己的 Python 环境。
- 源码路径会进入当前 AMO 子进程的模块查找路径。从其他目录调用时可给 bash 传入 amo.sh 的绝对路径。若浏览器无法从 Windows 访问 WSL 回环地址，可以使用 Windows 原生实例，或在已有 WSL 图形浏览器中访问同一回环地址。

## 管理

~~~bash
bash amo.sh restart
bash amo.sh backup "$HOME/amo-backup.sqlite3"
bash amo.sh export "$HOME/amo-export.json"
bash amo.sh revoke
bash amo.sh stop
~~~

backup 和 export 需要新的目标文件名。revoke 会撤销当前实例的配对。仅在确实要撤销时执行。恢复时先停止该实例及其采集器，然后执行 bash amo.sh restore 备份路径 --confirm。诊断、漂移实验和 Codex 采集通过相同入口转发，例如 bash amo.sh diagnostics show logic 和 bash amo.sh drift simulate。Codex 采集应指定已授权的记录根目录。仅运行 Dashboard 时无需启动采集器。

## 可选的 Linux 用户服务

~~~bash
bash amo.sh autostart show
bash amo.sh autostart enable
systemctl --user start amo-observatory.service
systemctl --user status amo-observatory.service
~~~

show 仅打印将要使用的配置。enable 需要当前发行版已运行 systemd 用户管理器，会把项目绝对路径、AMO_WSL_ENV、AMO_HOME 与 AMO_PORT 写入用户单元，并为后续 Linux 用户会话启用服务。要立即改由 systemd 管理，先停止手动启动的同一实例，再执行上面的 start。WSL 发行版的启动和生命周期仍由 Windows 管理。该单元随 Linux 用户管理器启动。[WSL 中的 systemd](https://learn.microsoft.com/en-us/windows/wsl/systemd)

~~~bash
systemctl --user stop amo-observatory.service
bash amo.sh autostart disable
~~~

disable 保留用户单元文件供检查。若移动项目或变更端口，在原环境先禁用，再审核已有单元文件。脚本遇到内容不同的同名单元会退出。

## 本机验证

Ubuntu 26.04、WSL2、CPython 3.12.15。按锁文件安装并再次执行离线安装，43 个已安装依赖通过兼容性检查。运行 bash amo.sh test -q 时，12 月 11 日复核时 114 项测试全部通过，Starlette 测试客户端报告一条 httpx 弃用提示。

验证使用临时 AMO_HOME 和端口 28765。Windows 与 Ubuntu 均读取到健康页，Dashboard 返回构建后的 HTML。测试完成本地配对、写入一条标明 replay 的人工事件、重启后读回、撤销配对和停止。已确认测试端口释放并清理临时数据库。systemd 用户单元通过 systemd-analyze --user verify，自动启动保持关闭。
