[English](README.md) | [简体中文](README_zh.md)

# Kuasar Sandbox

<img align="right" src="docs/assets/kuasar-sandbox-logo.svg" width="96" alt="Kuasar Sandbox 标志">

**面向有状态 AI Agent 的自托管 MicroVM 沙箱。**

Kuasar Sandbox 在拥有独立 Guest 内核的 MicroVM 中执行 Agent 生成的代码，
支持通过现有 E2B Python SDK 管理沙箱生命周期、执行命令和访问文件。
也适用于 Serverless、代码执行和强化学习环境。可部署在自己的 Linux 基础设施上。

[**用 Docker 快速体验**](docs/quickstart_zh.md) · [**E2B SDK 示例**](docs/sandboxes_zh.md) · [**观看 32 秒演示**](#查看工作流演示) · [文档](docs/README_zh.md) · [版本发布](https://github.com/kuasar-sandbox/kuasar-sandbox/releases)

**v0.4.0：** [无需等待整份远程 Checkpoint 复制结束即可开始恢复](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.4.0)。单节点部署的 Live Export 按需读取缺失的冻结状态，并在后台建立本地副本。目标端完成本地化前应保持源端可用，升级与源端退役要求见发布说明。

- **在 Agent 的多轮任务间保留状态。** 等待期间暂停沙箱，之后恢复同一逻辑会话及保存的进程内存和磁盘状态；需要重新启动进程时也可选择仅保留磁盘。
- **复用运行环境，避免每个实例从头初始化。** 构建可复用模板，从共享只读父层创建独立沙箱，按需加载快照和镜像数据。
- **让计算与内存资源服务于实际工作。** 节点资源准入、内存回收和暂停恢复支持高密度、突发式 Agent 负载。[性能测量方法与实测案例](docs/performance_zh.md)说明结果的适用条件。
- **掌控自己的基础设施。** 普通文件及 Bundle 可使用本地或共享文件系统；生产 Manifest Store 推荐 S3 兼容对象存储。管理网络身份及出入口。详见[部署](docs/deployment_zh.md)与[安全边界](docs/security_zh.md)。

在具备 KVM 的 Linux 主机上，Docker 体验提供真实 MicroVM 和小型 shell 文件系统，
无需源码构建或 Workbench。使用自有镜像或 E2B SDK 时，请按站点部署流程和 SDK 示例配置。

如果这个项目对你有帮助，欢迎在此仓库点个 Star，关注后续进展。

## 用 Docker 运行沙箱

使用原生 Linux x86_64 或 aarch64 主机、本地 rootful Docker Engine、cgroup v2、
KVM/TUN 及[所需内核能力](docs/node-infra_zh.md#前置条件与发布输入)。将下方
`<aggregate-tag>` 替换为所选 [Release](https://github.com/kuasar-sandbox/kuasar-sandbox/releases)
的完整 tag，保留 `release-` 前缀。使用未占用的容器名和新的专用卷。

```bash
RELEASE_VERSION='<aggregate-tag>'
IMAGE="ghcr.io/kuasar-sandbox/node-infra:$RELEASE_VERSION"
docker pull "$IMAGE"
docker run -d --tty --name ks-dev --pull=never --privileged \
  --cgroupns=private --cpus=4 --memory=6g --memory-swap=6g \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec --stop-timeout=420 \
  --network=bridge -v ks-dev-data:/var/lib/node-infra "$IMAGE" quickstart
docker exec ks-dev node-infra-run -- /bin/sh -c 'printf "hello from guest\n"'
```

预期从真实 MicroVM 输出 `hello from guest`。镜像提供节点、Guest 启动输入和小型 shell 文件系统；
首次启动为专用卷生成私有凭据。`node-infra-run` 等待就绪，命令结束后删除 Guest，节点继续运行，
供下一次调用使用。交互操作使用 `docker exec -it ks-dev node-infra-run -- /bin/sh`，
输入 `exit` 结束该 Guest。

4 CPU/6 GiB 是本地体验的预算。此 profile 不公开 API/data 端口，也不配置普通 Guest
互联网出口。[快速开始](docs/quickstart_zh.md)说明主机检查、健康、停止重启和清理；
自有镜像、SDK 客户端与网络策略按[站点部署](docs/deployment_zh.md#production-start)配置。

## 查看工作流演示

Agent 在等待下一批输入时暂停沙箱，恢复后继续原来的工作，无需重来。

<img src="docs/assets/kuasar-agent-workflow-v0.4.0-stable-zh.gif" width="768" alt="真实 SDK 测试的动画回放：处理四笔模拟订单、暂停、恢复同一沙箱及 Python 内存与文件状态、完成八笔订单并删除沙箱。">

[下载 MP4（32 秒）](docs/assets/kuasar-agent-workflow-v0.4.0-stable-zh.mp4?raw=true) · [运行 Workbench E2B 演示](test/demo/DEMO_zh.md)

动画基于 v0.4.0 Stable 在原生 Linux x86_64 KVM 环境、E2B Python SDK 2.25.1 上的真实测试，
使用模拟 Agent 任务和合成数据，不是实时模型推理或时延基准。动画界面并非实际产品 UI。

## 用 E2B SDK 保留沙箱状态

在[部署节点并配置 SDK 访问](docs/deployment_zh.md#production-start)后，即可使用现有 E2B Python SDK。
[沙箱使用示例](docs/sandboxes_zh.md)演示从模板创建沙箱、执行命令、写入文件、暂停、
连接同一个沙箱 ID、校验保留状态并清理资源。

上述 Docker 本地体验不公开 E2B 服务。SDK 需要所部署节点的 API URL、域名、凭据、
可信 TLS 设置及已发布的模板。[可运行的完整 E2B Demo](test/demo/DEMO_zh.md)
提供匹配发布版本的验证流程，包含模板创建和迁移。

## 快速导航

| 目标 | 指南 |
| --- | --- |
| 运行第一个真实沙箱 | [快速开始](docs/quickstart_zh.md) |
| 取得匹配的版本组合 | [安装](docs/installation_zh.md) |
| 构建应用模板 | [模板](docs/templates_zh.md) |
| 执行工作并管理保留状态 | [沙箱使用](docs/sandboxes_zh.md) |
| 理解能力和对象 | [概念](docs/concepts_zh.md)、[架构与功能树](docs/architecture_zh.md) |
| 部署和运行平台 | [部署](docs/deployment_zh.md)、[运维](docs/operations_zh.md)、[安全边界](docs/security_zh.md) |
| 部署独立 Kubernetes Worker | [Piloter 候选制品与验收](docs/node-infra_zh.md#kubernetes-worker-运行约定) |
| 更换版本或评估容量 | [升级](docs/upgrading_zh.md)、[性能](docs/performance_zh.md) |

## 能力与组件职责

平台可以从只读模板父层创建独立实例，也可以暂停后恢复同一个逻辑实例。
内存快照保存进程状态，仅磁盘保存状态会重新启动进程。明确的父层关系支持共享，
同时各实例保留自己的身份和可写变化。可移植状态仍要求目标端具备兼容执行输入、
完整依赖、密钥、网络所有权和资源准入条件。

数据可采用本地文件、命名共享文件系统和 Manifest/对象存储路径。Cache 加速访问，
不能替代持久制品保留。宿主建立的网络身份与不同作用域的凭据隔离平台使用者和 Guest 工作负载，
原生 egress 或部署方网关负责出口策略，API 与应用入口仍为独立路径。

| 组件 | 职责 |
| --- | --- |
| [orchestrator](https://github.com/kuasar-sandbox/orchestrator) | 受管生命周期、Build、访问、节点准入、观测、扩展及 Registry/Router/Placer 控制 |
| [sandboxer](https://github.com/kuasar-sandbox/sandboxer) | Runtime、E/S 制品、内存、块存储、本地资源执行与 Guest/VMM 集成 |
| [accelerator](https://github.com/kuasar-sandbox/accelerator) | 通用数据契约、传输处理、持久 Store、Cache 和镜像生产库 |
| [connector](https://github.com/kuasar-sandbox/connector) | eBPF/TC 网络、隔离、可信身份、原生 Geneve egress 及 TAPFD 交接 |
| [guest-runtime](https://github.com/kuasar-sandbox/guest-runtime) | Guest Runtime bundle、独立版本化的 VMLinux、flatten CLI 和原生交付输入 |

主仓维护跨组件设计、验证、开发基础设施和聚合发布，各组件仍可独立使用。
[功能树](docs/architecture_zh.md#功能树与权威主题)列明各能力的权威文档与实现边界。

## 从第一个 Guest 到自己的应用

1. 用已发布的 node-infra 镜像和空的私有卷[执行 Guest 命令](docs/quickstart_zh.md)。节点持续运行，可反复执行；每条命令创建新的 MicroVM，执行后删除该实例。
2. 配置站点凭证、持久数据、资源池和 API/data 入口，[部署自己的服务](docs/deployment_zh.md#production-start)。Guest 或 Build 需要出网时，启用原生 [egress 网关](docs/node-infra_zh.md#native-egress)。体验 profile 不会配置公共 E2B 服务。
3. [构建应用模板](docs/templates_zh.md)，保存 canonical ID，再[创建、访问和恢复实例](docs/sandboxes_zh.md)。
4. 需要统一入口和多节点选择时，部署 [Registry + Router + 两个 Node](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/cluster_zh.md#minimum-cluster)。起步可直接维护 Group，Placer 和分布式缓存按需添加。

Workbench 提供开发和验证环境。[Demo](test/demo/DEMO_zh.md) 和[发布验证](test/QUICKSTART_zh.md) 用于检验匹配版本，不是运行系统容器的前提。

## 版本与支持范围

选择一个 [Stable 版本](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/latest)或明确的 Preview，
保留精确 Tag。聚合版本选择六个组件发布单元：accelerator、connector、sandboxer、orchestrator、
Runtime 和 VMLinux，它们的版本可以不同。新聚合版本提供原生 Linux x86_64 和 aarch64 输入，
历史版本保留其已经发布的架构集合。

Stable/Preview 表示发行通道。生产部署仍需验收容量，并配置 TLS、可靠存储、网络策略与凭据。
[架构](docs/architecture_zh.md)说明支持的能力，[性能](docs/performance_zh.md)记录实测结果及其条件。
[发布维护](docs/release_zh.md)说明版本选择与发布，[升级](docs/upgrading_zh.md)说明对保留工作负载的影响。

## 文档

[文档目录](docs/README_zh.md)提供全部平台任务和组件契约。英文使用默认文件名，持续维护的
中文对应文件采用 `_zh.md`。已有英文单语文档仍符合要求。

开发工作从[源码工作区与构建测试](CONTRIBUTING_zh.md#source-workspace)、[Workbench](workbench/README_zh.md)、
[测试组织](test/README_zh.md)和 [CI](docs/ci_zh.md)开始。性能方法与带版本证据见[性能](docs/performance_zh.md)。

## 贡献与安全

阅读[贡献指南](CONTRIBUTING_zh.md)，选择拥有该行为的仓库。各仓可以独立完成检查并合入。
只有变更确需联合验证多个仓的未发布源码时，才按 [CI 指南](docs/ci_zh.md)声明互相引用的 companion。
安全漏洞通过 [SECURITY](SECURITY_zh.md) 中的私有渠道报告。

## 许可证

项目原创内容采用 [Apache License 2.0](LICENSE)。第三方和其他许可证材料保留各自声明与署名，
[贡献指南](CONTRIBUTING_zh.md)说明贡献许可。
