# T3 Research Flow

在 T3 Code 里同时管理多个论文实验。每个实验有独立的 Codex 会话、Git 工作树和运行记录。主会话负责整理证据，监控会话集中显示进度，需要对照两组结果时再让指定的实验会话互相提问。

**v0.1.0** · Linux · Python 3.10+ · Git 2.28+ · 中文技能和界面

## 下载安装

在 **T3 Code 实际执行命令的 Linux 机器** 上，以自己的普通账号操作。远程训练时通常是服务器端。主会话和实验会话要使用同一个 T3 项目、同一个 Linux 账号和同一份本地状态目录。

从 GitHub 仓库的 **Releases** 下载 `t3-research-flow-0.1.0.tar.gz` 和 `SHA256SUMS`，在下载目录执行以下命令。也可下载 ZIP 解压，或克隆仓库后从安装步骤开始。

```bash
sha256sum --check --ignore-missing SHA256SUMS
tar -xzf t3-research-flow-0.1.0.tar.gz
cd t3-research-flow-0.1.0
python3 install.py
python3 install.py --check
```

请确认校验输出中你下载的包显示 OK。安装器仅使用 Python 标准库，无需 sudo、pip、数据库服务或开放端口。检查成功时会显示 `Installation verified`。保留安装时所用的 Python 解释器，训练程序可以使用另一套环境。

### 环境要求

- Linux 需要可读的本用户 `/proc` 进程信息、可执行的用户目录、Git 和带 SQLite 窗口函数支持的 Python。安装时会检查 Git、Python 和 SQLite。
- 在 T3 Code 中使用支持技能和 `functions.exec` 的 Codex。会话要能使用 T3 的项目、会话读取和发送工具。自动创建实验需要独立会话和 worktree 支持。实时内嵌面板需要项目级 MCP 配置和 MCP Apps 支持。
- 使用标准的 `~/.codex` 或位于用户主目录内的绝对路径 `CODEX_HOME`。安装、更新和卸载时使用相同设置。目标目录须归当前用户所有，避免经过符号链接。
- 实验项目需要有初始提交，项目及 Git 元数据由当前用户持有。只运行自己信任的训练代码。

## 先用 CPU 试跑

在发行包根目录执行以下命令。它会创建一个新的临时 Git 仓库，里面只有一份示例脚本。也可以跳过这一步，直接按[使用指南](GUIDE.md)接入自己的项目。

```bash
demo_dir="$(mktemp -d "$HOME/rf-demo.XXXXXXXX")" &&
  cp examples/cpu_demo.py "$demo_dir/" &&
  git -C "$demo_dir" init -q -b main &&
  git -C "$demo_dir" add cpu_demo.py &&
  git -C "$demo_dir" -c user.name=Demo -c user.email=demo@localhost -c commit.gpgSign=false commit -qm "Add CPU demo" &&
  printf '在 T3 Code 打开这个目录  %s\n' "$demo_dir"
```

将打印出的目录作为**独立项目**在 T3 Code 中打开。依次新建三个普通对话，每个对话只发送对应的一段话。首次使用可以显式调用技能，后续直接用自然语言。

**① 主会话**

> $research-init 你是研究主 Agent。这个项目要用线性回归拟合 y = 2x + 1，观察均方误差。根据代码初始化研究记忆，先不跑实验。

**② 监控会话**

> $research-monitor 你是项目的独立监控窗口。启用并打开实时面板，只在实验确实需要我协助时提醒我。

**③ 实验会话**

> $research-join 你是本项目的实验 Agent，负责 CPU 基线。登记后读取研究目标，在独立工作树用 $research-run 运行一次 python3 cpu_demo.py，只用 CPU。核对最终 mse、weight 和 bias 后向主会话汇报一次。

示例用标准库执行 12 步梯度下降，默认约 11 秒，不下载数据。面板会从空列表变为一个实验，进度条随训练更新。展开实验可看指标。收到报告后，在主会话说「查询刚才基线的实验记录，列出最终均方误差和代码版本」。如果某一阶段没有继续，先在原会话查询当前状态，避免重复启动。

## 日常工作

| 想做什么 | 在哪里说 | 对应技能 |
| --- | --- | --- |
| 初始化研究目标、架构、进展、评测口径 | 主会话 | `$research-init` |
| 从已有提交或某次运行创建新会话 | 主会话 | `$research-new` |
| 把手动创建的对话登记成实验 | 新会话 | `$research-join` |
| 按指定设备跑实验，监控、排错 | 实验会话 | `$research-run` |
| 只让 E002 向 E001 询问训练设置 | 主会话或相关实验会话 | `$research-sync` |
| 提交一次整组报告，或按要求提前汇报 | 实验会话 | `$research-report` |
| 查摘要和证据，或明确要求主会话保存新决策 | 已登记的研究会话 | `$research-memory` |
| 打开实时面板，接收待人工处理的问题 | 监控会话 | `$research-monitor` |

面板打开后约每两秒读取一次状态，无需模型持续轮询。会话间发送使用队列，对方忙时会稍后处理。用户决定 GPU、跨实验沟通对象和研究决策。实验报告按流程归档，讨论中的想法仅在用户明确要求保存后写入研究记忆。

更多例子见[使用指南](GUIDE.md)。将自己的训练程序接入进度和指标时，参考 [CPU 示例](examples/cpu_demo.py) 对 `RF_PROGRESS` 和 `RF_METRICS` 的写法。

## 数据和运行边界

- 安装器写入 `~/.local/lib/research-flow`、`~/.local/bin/research-flow`、Codex 的八个 `research-*` 技能目录和 `~/.local/state/research-flow`。项目级监控在首次启用时登记 `research_live` 和运行菜单项「实验监控 · 实时」。
- SQLite、训练日志、运行参数、输出和本地工作树保留在本机。会话内选取的资料和报告会通过 T3 和所选模型处理。所有会话共用一个系统账号，角色约定和 Git 工作树不能隔离恶意代码。
- 训练子进程会继承环境。请从受信任的仓库启动，避免把凭据写入代码、配置、命令、摘要或日志。为数据、缓存、权重和输出设置明确的读写范围。
- 工作流在项目 Git 仓库中创建工作树、分支和 `refs/research-flow/snapshots/` 下的快照引用，可能含有未提交代码。推送仓库镜像前请先检查这些引用。工作流自身不自动推送、合并或清理工作树。
- 使用 T3 的排队、报告和人工求助功能时，请保持 T3 和所需连接在线。终端面板只显示状态。它不会替代实验 Agent 作决策。

## 更新与卸载

先让运行中的任务结束。在新版解压目录再次执行 `python3 install.py` 和 `python3 install.py --check`。若检测到冲突或手工修改，先核对并备份提示的文件。更新后在监控对话重新打开面板，旧消息保留原界面。

卸载前，在已启用实时监控的 T3 项目中停用本工具的 `research_live`，移除「实验监控 · 实时」运行脚本。然后在发行目录执行以下命令。

```bash
python3 install.py --uninstall
```

卸载保留修改过的文件、研究数据库、运行产物、Git 工作树、分支和会话。请在确认不再需要这些数据后单独管理它们。

## 常见问题

- **找不到技能**　检查安装和 T3 使用的 HOME、CODEX_HOME 与执行机器是否相同，打开新的 Codex 会话并输入 `$research-init`。
- **没有实时面板**　确认是独立 T3 项目，已成功初始化并启用监控。可在项目运行菜单选「实验监控 · 实时」，按 q 退出。标注「快照」的消息不会自动刷新。
- **面板没有百分比**　训练脚本要写入 `RF_PROGRESS`。没有逐步进度时只显示已有的运行记录及整组完成情况。
- **没有 Git 提交或目录不属于当前用户**　请先在自己有权使用的本地仓库建立基线。不要让多个用户共用可写的实验目录。

## 开发与验证

```bash
python3 -B -m unittest discover -s tests
node --test tests/bridge.test.cjs
python3 scripts/build_release.py
```

桥接测试使用 Node.js 22 和模拟的 T3 接口。可选的浏览器回归测试需要可加载的 `playwright-core` 和指向 Chromium 的 `RF_CHROME`，执行 `node --test tests/monitor-search.test.cjs`。这些测试工具不属于安装依赖。构建脚本只打包列明的文件，输出在 `dist/`。

本版本提供下载和本地部署，暂未附加开源许可证。
