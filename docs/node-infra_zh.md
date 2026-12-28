[English](node-infra.md) | [简体中文](node-infra_zh.md)

# 部署与运维 node-infra 系统容器

本指南使用 **node-infra** 镜像交付一个 kuasar-sandbox 数据面节点，对应部署包提供
宿主服务工具和示例。本指南负责宿主与容器绑定、安装及实例生命周期。组件原生配置和 API 的完整契约仍由组件仓库
维护。平台节点池路由、宿主设备分配和外部 Cache/Store 服务部署各有其责任方。

## 选择使用入口

| 任务 | 入口 | 额外输入 |
| --- | --- | --- |
| 执行第一个 Guest 命令 | 下方 Docker 命令 | 专用空卷；profile 初始化原生输入。 |
| 使用自己的站点配置 | [直接使用 Docker 开发](#直接使用-docker-开发) | 原生配置、凭据、持久路径及资源预算。 |
| 通过停止/恢复钩子管理宿主服务 | [安装与日常操作](#安装与日常操作) | 匹配的部署包与 rootful Podman/Quadlet。 |
| 管理 Worker Pod | [Kubernetes Worker 运行约定](#kubernetes-worker-运行约定) | Pilot Operator 和兼容的 node-infra 镜像。 |

## Kubernetes Worker 运行约定

[Piloter](https://github.com/kuasar-sandbox/piloter) 提供可选的 Kubernetes
部署方式，当前处于**候选验证阶段**。每个 Worker 独立管理 API、Proxy、模板和数据。
调用方应随沙箱 ID 保存所属 Worker 的地址。同一节点可运行多个 Worker，已有沙箱
不会在副本间迁移。首轮验证范围为可信 Linux amd64 节点、K3s 1.34.3、containerd
2.1.5、IPv4 和独立的本地文件系统卷。其他 CSI 和网络组合需要单独验证。
常规 v0.4.0 发行包缺少所需的维护接口。

### 配套候选制品

在可信 Linux amd64 源码工作区准备原生构建记录 `node-infra-x86_64.json`
及同目录的 OCI 归档。可在六仓工作区执行
`make node-infra-image TARGET_ARCH=x86_64` 生成两者。选择已检视、工作树干净、
具备配套 CRI 协议和安装、导入、恢复工具的 Piloter 提交。构建需要 Go 1.25 及以上、
Make、Git 和 Python 3.11 及以上。在主仓设置 `RECEIPT`、`PILOT_SHA`（完整提交）、
`PILOT_VERSION` 和 `CA_BUNDLE`（公开 PEM 根证书）后执行下列命令。

```sh
python3 -B release/kubernetes.py --receipt "$RECEIPT" --piloter ../piloter \
  --revision "$PILOT_SHA" --version "$PILOT_VERSION" --ca "$CA_BUNDLE" --output candidate
(cd candidate && sha256sum -c SHA256SUMS && tar xzf piloter-linux-amd64.tar.gz)
```

工具保留原生 node-infra 归档的全部字节，检查镜像内的组件记录和 CRI 接口，将
两份镜像摘要写入 `compatibility.json`。随验收结果保留原始校验和。命令只生成
本地候选制品。首次安装按解包后的 `piloter/README.md` 和
`piloter/docs/quickstart_zh.md` 操作，在所有可选节点导入两份归档。升级前备份
站点文件、密钥、绑定记录和卷，在维护窗口显式指定配套 Worker 摘要和 helper 镜像，
核对各 WorkerSet 的有效修订。ACL 热更新产生新修订并保留 Pod。同镜像的普通排空
默认自动执行，可设为手动，保留数据。Worker 镜像摘要变化时，逐台人工排空、封闭并
确认退役。每个新代都需准备新卷、绑定、密钥和初始化输入。已发放启动许可后回退
镜像也遵循同一规则。确认初始化和就绪后再继续下一台。滚动完成后核对运行中的
两份镜像。保留上一组制品、站点文件和凭据供回退。
恢复步骤见包内 `piloter/docs/recovery.md`，禁止删除卷身份标记来强行接管。

### 双节点候选验收

主仓源码 CI 通过 `make test-release-tools` 离线检查打包和验收前置条件。
可信实验环境的作业需独立运行下列实机测试，使用同一批候选制品。
**测试会中断出站、删除一个 Operator Pod 并使第二台节点离线。**
集群控制面、测试进程和返回 HTTP 200 的探测服务均需独立于第二台节点。
使用独立 kubeconfig 和实验环境专用可执行文件 `POWER_HOOK`，仅对指定的第二台
节点处理 `stop NODE` 和 `start NODE`，应支持重试启动并保留独立的恢复手段。

从配套包安装双副本 Operator 和 `pilot-site`，保留空的工作命名空间。设置
`LAB_CONTEXT`、`PRIMARY`、`SECONDARY`、`STORAGE_CLASS`、
`PROBE_URL`（`http://IPv4:port/path`）和新的结果目录 `RESULTS`。
StorageClass 需采用 WaitForFirstConsumer。主节点预留一台、第二节点预留两台
Worker 的资源，每台 4 核、9 GiB 内存和 32 GiB 存储卷。除历次保留卷外，本次需为
4 份卷预留空间，含镜像回退测试时需预留 8 份。安装 `e2b==2.25.1`，
按快速入门准备 `$INPUTS/seed` 私有目录。来宾系统需提供 root、Bash、head 和 timeout。

```sh
python3 -B test/kubernetes/acceptance.py --context "$LAB_CONTEXT" \
  --artifacts "$INPUTS" --piloter candidate/piloter --namespace research \
  --primary "$PRIMARY" --secondary "$SECONDARY" --storage-class "$STORAGE_CLASS" \
  --probe-url "$PROBE_URL" --node-hook "$POWER_HOOK" --output "$RESULTS" --retire-test-data
```

测试检查已安装的镜像摘要、SDK 操作、真实流量、出站中断恢复、主副本切换、
有序替换和节点恢复。修改再还原 Pod 注解时分别验证自动和手动排空。通过未满足的
就绪条件使新 Pod 在获发启动许可后仍未就绪，再验证单台回退、原数据绑定和同伴
持续可用。验证实际镜像回退时，预先导入上一版兼容镜像并在安装时批准其摘要，追加
`--previous-image REPOSITORY@sha256:DIGEST`。两次换版均在新 Pod 上导入测试
Bundle 并通过业务探测后才确认初始化。回到原摘要时使用第三代数据。

`--retire-test-data` 仅授权脚本对**本轮新建的可丢弃测试数据**逐个操作确认。
测试验证非空组删除被拒绝、缩容后扩回使用全新 Worker 和存储，随后按序号降序
退役，缩零后删除组，核对各代 PVC 仍绑定原 PV。回收存储须独立授权。
以退出码为零且 `events.jsonl` 最后一项为 `retired` 判定通过。如中途失败，
先检查事件并处理阻塞的操作。禁止上传私有输入目录。

### 运行与存储

Pilot 为每个 Worker Pod 启动一个特权系统容器。镜像需要包含 CRI 入口和 Conductor
维护接口。Pilot 设置 `NODE_INFRA_CRI=1`，挂载站点配置，安装
`/opt/pilot/pilot-ctl`，投影身份、服务账号令牌、内部管理凭据和
`/opt/pilot/net/areas.json`。镜像以 `/sbin/init` 作为 PID 1，要求独立的 PID、
网络和挂载命名空间、可写根文件系统、私有的 `/run` tmpfs、可委派且设置 CPU
和内存限制的 cgroup v2、KVM、TUN 及 BPF 支持。仅在受信任的节点部署，并用准入
策略保护 Pod 及其输入。Operator 负责替换 Pod，重启策略为 `Never`。

启动交换机和 Conductor 前，`node-infra-cri.service` 锁住独占 PVC 的根目录
`/var/lib/node-infra`。启动许可通过后，以原子替换和 fsync 将 WorkerSet UID、
序号和 Pod UID 写入 `.pilot-identity`。获取锁失败、未识别的非空卷、身份不匹配
或重复使用上次记录的 Pod UID 均阻止启动。systemd 持锁至网络清理结束。
存储需要支持目录 flock 和 fsync。节点失联时必须独立确认旧节点已隔离，
目录锁无法确认旧虚机和存储客户端都已退出。

启用 Area 时，镜像按 Pod IPv4 地址定位 CNI 网卡，使用原生共享 Pool。私有网络
命名空间和本地 veth 对随 Pod 回收，主网络命名空间保留 CNI 网卡和默认路由。
预留 `198.18.0.1` 作为本地 Geneve 入口。选择与 Connector 兼容的 CNI，验证
实际业务流量和强制停止后的回收。Pilot 通过 `pilot-ctl manage` 请求更新策略，
CRI 入口串行加载并核对网关进程、配置代次和原生健康状态。策略更新失败将关闭
普通出站。启用或停用整条出站链路需要更换 Pod。恢复前检查
`journalctl -u node-infra-cri -u node-infra-network -u connector-egress -u node-infra-manage`
及 `/usr/libexec/node-infra/node-infra-runtime health` 探针。

CRI 在允许写入前检查 node-ctl 维护协议。CRI 或网络准备失败时，系统请求容器内
PID 1 以状态码 78 退出。先查看退出容器的日志并修正配置，再等待 Pilot 确认旧执行
已经终止且卷已释放。

`node-infra-cri-reload.service` 负责完成一次策略更新，调用方断线后可以重试。
网关必须推进配置代次，或在确认停止后重新启动。仅有配置文件一致无法确认应用成功。
超时或更新失败会停止出站。可检查该单元日志，对比
`/run/node-infra/cri-areas.applied` 和投射文件 `/opt/pilot/net/areas.json`
的 SHA-256。这些状态仅属于当前 Pod，禁止跨实例复制。

## 用 Docker 运行第一个 Guest

使用满足[主机要求](#前置条件与发布输入)的原生 Linux 主机。从
[Releases](https://github.com/kuasar-sandbox/kuasar-sandbox/releases) 选择已发布的聚合版本，
替换下方 `<aggregate-tag>`，保留 `release-` 前缀。使用未占用的容器名和专用空卷。
镜像提供节点服务和 Guest 启动输入，`quickstart` 初始化私有凭据及 shell 工作负载。
离线使用时，先导入对应 Docker 归档，把 `IMAGE` 设为导入后的镜像 ID，替代前三条命令。

```sh
RELEASE_VERSION='<aggregate-tag>'
IMAGE="ghcr.io/kuasar-sandbox/node-infra:$RELEASE_VERSION"
docker pull "$IMAGE"
docker run -d --tty --name ks-dev --pull=never --privileged \
  --cgroupns=private --cpus=4 --memory=6g --memory-swap=6g \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec --stop-timeout=420 \
  --network=bridge -v ks-dev-data:/var/lib/node-infra "$IMAGE" quickstart
docker exec ks-dev node-infra-run -- /bin/sh -c 'printf "hello from guest\n"'
```

`node-infra-run` 等待实例初始化和空闲 runner，在新的 MicroVM 里执行传入的命令，返回标准输出、错误和退出码，随后删除本次 Guest。命令使用节点内的 Conductor 和 Proxy，无需暴露宿主端口或配置 Guest 互联网出口。示例给整个节点分配 4 CPU、6 GiB 内存。

若客户端收到 SIGKILL，它无法发出最后的删除请求。可用标准错误中打印的 sandbox ID 通过 Conductor 删除该 Guest。仍在运行的 Guest 遵循原生 TTL 和暂停策略。

Quick Start 使用随镜像提供的 shell 输入，并拒绝挂载外部站点配置；E2B 服务、自有模板和集群应使用独立的配置化实例。
开箱模式首次启动时初始化专属空卷，生成实例凭据，用随镜像提供的 Linux shell 根文件系统离线生成 Image Manifest Bundle。仅磁盘导出和带内存快照也默认使用 Manifest Bundle，按原生 `@manifest` 引用读取。恢复时需保留卷和所引用的基础 Bundle。使用 `docker stop ks-dev` 正常停机，`docker start ks-dev` 复用同一卷。并行运行的节点各自使用独立卷。使用站点原生配置时，采用下文的部署方式。

## 前置条件与发布输入

使用原生 amd64 或 arm64 Linux 宿主，提供 cgroup v2、可用的 KVM/TUN、网络空间、
BPF/TC 与 userfaultfd。生产使用宿主 systemd 和 rootful Podman/Quadlet；开发可以直接
使用 rootful Docker，包括 cgroupfs driver，无需 Podman 或宿主 node-infra unit。
两种路径均使用同一镜像，由 systemd 担任容器 PID 1。部署包 `release.json` 记录所选支持基线；随包平台 E2E 验证实际模板。
systemd 启动或 generator 检查成功，不能单独作为 VM 与恢复验收通过的证据。

按所选路径，从同一聚合版本获取需要的输入：

| 输入 | 用途 |
|---|---|
| `ghcr.io/kuasar-sandbox/node-infra:<version>` | 多架构 OCI 镜像，选择并记录具体平台 manifest。 |
| `node-infra-<version>-linux-<amd64|arm64>.oci.tar.gz` | 对应平台镜像的离线归档，通过 `podman load` 导入。 |
| `node-infra-<version>-linux-<amd64|arm64>.docker.tar.gz` | 同一 OCI 镜像的 Docker 兼容离线归档，通过 `docker load` 导入，由 `node-infra-v2` 提供。 |
| `node-infra-deploy-<version>.tar.gz` | 宿主工具、完整 Quadlet 模板、运行钩子、示例和本指南。 |
| 对应 workbench 和 `platform-<version>.tar.gz` | 可重复验收环境与对应测试。 |

沿现有 GitHub Release asset size/digest 字段校验下载。`release.json` 记录镜像
index/平台 manifest、镜像配置 ID 与离线归档的对应关系。归档校验值、镜像配置 ID
和 manifest digest 分别标识不同对象。镜像的组件身份也记录在
`/usr/share/node-infra/image.json`。

使用受管宿主服务时，在启动前获取或导入镜像，核对平台与镜像身份，保留 Quadlet 模板中的 `Pull=never`。
例如：

```sh
sudo podman load --input node-infra-VERSION-linux-amd64.oci.tar.gz
# 或从仓库获取所选平台 manifest：
sudo podman pull ghcr.io/kuasar-sandbox/node-infra@sha256:PLATFORM_MANIFEST_DIGEST
```

镜像包含全部节点二进制及默认引导资产。正常启动链包括 Conductor、Proxy、Connector
及其执行 units；Telemetry 使用原生 systemd 启用方式。Cache/Store 端点由节点级
存储访问层提供，部署工具不启动这些外部服务。

## 准备默认宿主网络部署

一个宿主部署一个实例、无需专用 transit 出口时，保留模板的 `Network=host`。
无需预建主网络空间、准备特定名称的入口接口或 transit 设备。Conductor 和 Proxy
按原生配置的地址/端口监听，使用宿主现有网络。保持 loopback UP，并提供可用路由、
DNS、KVM/TUN、cgroup 委托及实例私有持久目录。

工具将本地运行器实际使用的网络空间固定在实例私有运行目录中，不假定
`/proc/1/ns/net` 就是该上下文。预检查核对 Podman 选中的网络空间，启动与状态检查
核对主容器和保留句柄的身份。工具与 rootful Podman 必须在同一本地宿主上下文执行。

默认三平面为主网络（Conductor API 与 Proxy 入口）、`sw0-switch`（vSwitch）及
`mgmt`（管理）。Connector 默认使用 `mgmt_extracts: ["mgmt:mgmt0:169.254.169.254/32"]`，
保留 `mgmt_services: ["169.254.169.254:80:127.0.0.1:19254"]`。Proxy 与 Telemetry
使用原生 `proxy_netns: mgmt`；Telemetry 仍需显式启用。

Proxy master 在主网络创建数据监听；worker、后端连接与 MMDS 监听使用 MGMT，
Conductor 经原生控制通道提供 MMDS 策略。客户 xproxy worker 的连接使用 worker 网络
空间；master 扩展创建的连接使用主网络。不要将整个 Proxy service 放入 `NetworkNamespacePath`。

runtime 仅在经过归属验证的管理 peer 上配置服务 VIP 与设备级 `route_localnet`。
Connector 安装按设备限定的浮动地址回程路由。预检查进入实际管理平面（包括借用的网络
空间），允许外部 egress 已有默认路由。默认布局保留宿主原有 metadata VIP、路由和监听；
主网络 API/数据监听冲突仍明确失败。显式旧原生布局继续生效；更换默认布局需要维护重建，
不承诺热迁移或自动改写配置文件。

提供可达的外部 Cache/Store 端点及文件型制品。UDS 挂载提供方持有的父目录，使
socket 重建后仍可见。存储端点不会让任意宿主文件自动在容器内可见，host 网络也
不会自动提供文件访问。

默认 Connector 配置不启用 transit。Proxy 入口、guest Exec 和 MMDS/管理通信仍可用，
但不提供 guest 普通互联网出口。此部署不安装 NAT 或 GENEVE 网关。

Quick Start 使用随包 shell 输入并拒绝外部站点配置挂载。需要 E2B 服务、自定义模板或 cluster 时，请创建独立的配置化实例。默认不提供普通 Guest 出口，需要时按[原生 egress](#native-egress)启用。

## 使用原生路径配置

Quadlet 管理镜像、网络空间、设备、挂载、实例资源额度及宿主服务依赖。组件原生文件
管理组件配置，不另设 `node.yaml` schema。

| 服务 | 二进制命令 | 主配置 |
|---|---|---|
| `node-conductor.service` | `node-ctl conductor serve` | `/etc/node-conductor/conductor.yaml` |
| `node-proxy.service` | `node-ctl proxy serve` | `/etc/node-proxy/proxy.yaml` |
| `node-telemetry.service` | `node-ctl telemetry serve` | `/etc/node-telemetry/telemetry.yaml` |
| `connector-vswitch.service` | `connector-ctl vswitch serve` | `/etc/connector-vswitch/vswitch.yaml` |
| `connector-egress.service`（可选） | `connector-ctl egress serve` | `/etc/connector-egress/gateway.yaml` |

启用 Host 指标时，启动 `node-telemetry.service`，在
`/etc/node-telemetry/conf.d/` 的 Telemetry 配置中把标准 `otlp/host` 接收器
接入指标管道，并选择所需的 exporter。HTTP transport 设为 `unix`，端点设为
`/run/sandbox-telemetry/host.sock`。服务为可信组 `kuasar-telemetry` 创建
受限目录。容器内的 Host 组件可以直接使用该 Socket。宿主机上的 Cache/Store
若需接入，应共享该目录、对齐组权限，并将 `KS_HOST_OTLP_SOCKET` 设为各服务
挂载空间内的 Socket 路径。

Conductor、Proxy、Telemetry 与 vSwitch 先读取镜像主文件，再读取按名称排序的 `/etc/<component>/conf.d/*.yaml`。
启动脚本向原生加载器传入一个明确的 `--config PATH[:PATH...]` 参数值。对象递归
合并；后层标量和列表替换前层值，覆盖层 null 删除继承字段。vSwitch 预检和启动脚本都按文件名排序，跳过隐藏文件。
交付的全部 Connector 文件使用 YAML。Manifest 保留原生单文件入口
`/etc/node-infra/manifest.yaml`。Egress 使用 `gateway.yaml` 和显式 `area_files`，不参与 `conf.d` 合并。

站点策略放在 `50-platform.yaml`，实例绑定放在 `90-instance.yaml`。挂载单文件或
`conf.d` 目录，保留镜像主配置。客户 Containerfile COPY 使用相同路径。保留
`/opt/node-infra/bin/` 下的相邻 helper 关系，以及 `/opt/node-infra/boot/` 下默认的
`vmlinux` 和 `sandbox-runtime.bundle`。

按部署提供原生域名与监听、鉴权/TLS、加密密钥和 Manifest 端点。默认内部 API/数据
端口为 3000/3001。私有配置文件由 root 持有并限制访问。以下为实例覆盖片段，不替换
主配置：

```yaml
# /etc/node-conductor/conf.d/90-instance.yaml
api:
  domain: sandboxes.example.com
  listen: 0.0.0.0:3000
# 添加本部署的原生 encryption_key 和 API TLS/鉴权设置。
sandbox:
  boot:
    overlay_diff_template: "mkfs://ext4?size=4G"
```

普通 Image 冷启动使用内置 `mkfs://ext4?size=4G` 按需创建独立可写 overlay，不需要预制文件系统文件或外部 `mkfs.ext4` 命令。按应用设置大小。需要自定义文件系统特性时才选预格式化文件，并按[块存储指南](https://github.com/kuasar-sandbox/sandboxer/blob/main/docs/block-storage_zh.md)评估 journaling 与恢复取舍。

Build 工作负载单独配置原生 `builder.diff_template` 及源/发布依赖。命名文件制品
使用原生 `checkpoint.remote.ref_location_parent` 映射和对应目录挂载。引导资产
查找与快照兼容性继续使用原生行为。

<a id="cluster-attachment"></a>

### 将实例接入集群

交付的 `examples/cluster/conductor.yaml` 和 `proxy.yaml` 是原生配置 overlay。将它们挂载或 COPY 到 `/etc/node-conductor/conf.d/90-cluster.yaml` 和 `/etc/node-proxy/conf.d/90-cluster.yaml`，保留镜像 base 文件。为每个实例替换 Node ID、公共 domain、Registry endpoint 与通告地址。Router 分别访问 Conductor 的私网明文 API 3000 和 Proxy 的私网明文 data 3001，两个 endpoint 必须独立；NodeLink 另配 mTLS 凭据。API/data 仅对可信基础设施开放，公共 TLS 在 Router 或前置 LB 终止。

除已交付的配置挂载外，将 root 所有的私有证书目录只读挂载进去。Quadlet 使用实际宿主路径，例如：

```ini
[Container]
Volume=/etc/kuasar/node-a/tls:/etc/node-conductor/tls:ro
```

Docker 对应 `-v /etc/kuasar/node-a/tls:/etc/node-conductor/tls:ro`。目录包含集群信任配置中的 `node.pem`、`node.key` 和 `ca.pem`。bridge 网络下，通告 Router 真正可达的宿主地址/转发端口；容器私有地址或未发布默认端口不能服务外部 Router。不能将凭据配置为仅宿主可读、Conductor 挂载空间内不存在的路径。

每个 Node 使用独立持久 `/var/lib/node-infra`，保留其 Node DB/加密密钥。只共享可移植模板需要的 artifact 后端或明确配置的命名文件位置。启动前按普通实例流程配置加密密钥和来源/发布路径；cluster overlay 不负责创建它们。Registry/Router 和可选 Placer 在 node-infra 容器外运行，使用独立持久的 Registry 元数据和原生角色配置。

实例启动后检查 NodeLink 接入，通过该实例的本地 admin socket 安装租户根凭据对，再用 `E2B_API_KEY` 执行 Group apply。连接 Registry 不会自动安装根凭据或 Group。原生 admin 命令在该实例内执行，例如 `podman exec node-infra-node-a node-ctl manifest-key list --socket /run/sandbox/node-ctl.socket`。根密钥不放在命令行参数或共享日志中，沿用管理侧可信环境/秘密交付方式。

[最小双 Node 集群示例](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/cluster_zh.md#minimum-cluster)给出完整根凭据安装、直接 `group apply`、精确 Group revision/当前 registration 发布检查、Build 与 SDK 验收。`node-infra-ctl status` 检查实例健康，不认证 Group 发布或模板 runtime 资格。runtime inventory 改动遵循原生 [runtime 排查说明](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/cluster_zh.md#runtime-目录与选点诊断)，通过正常节点维护/重启后再开放准入。

### 资源池与自定义应用

外层 `CPUQuota`/`MemoryMax` 约束整个实例及其 VM 后代。原生资源池描述可分配的
净预算，需为管理和 Proxy 进程预留空间。部署包 `examples/multi-pool/` 包含
Runner/Builder 映射及 placement 片段；需要时在片段中配置实际宿主 CPU/NUMA
亲和关系。宿主 `MemTotal` 不等于已经确认的容器额度。

部署包 `examples/extensions/` 通过 `paths.conductor_executable` 和
`paths.proxy_executable` 选择 xconductor/xproxy。按基础镜像匹配的 SDK 构建，安装
root 持有的可执行文件，由官方 node-ctl 完成原生 bootstrap。私有配置由应用读取；
环境设置通过实际组件服务上的 systemd `EnvironmentFile` 传入。固定版本的私有
路径可保持 Proxy worker 重启时的输入一致。`node-ctl config` 静态检查不执行
Configure/BindRuntime，需要验证真实自定义应用启动与请求。

## 安装与日常操作

在展开的部署包中，将 `templates/node-infra.container` 复制为实例文件，替换其中
标记的宿主绑定值。保留交付的权限、网络恢复挂载和生命周期钩子。实例额度配置在
`[Service]`；检查前准备引用的原生配置文件和目录。

将 `Image` 设为 `sha256:<64位十六进制配置ID>` 或带摘要的 registry 引用。
即使 `podman image inspect` 返回的配置 ID 没有前缀，也要补上 `sha256:`。
使用预置配置的客户镜像时，移除对应配置的 `Volume` 条目，或只挂载具体站点文件：
挂载整个 `conf.d` 目录会遮蔽镜像内的内容。保留实例的数据与恢复挂载。

```sh
sudo ./bin/node-infra-ctl install --name node-a --unit ./node-infra-node-a.container
sudo ./bin/node-infra-ctl check --name node-a --json
sudo systemctl daemon-reload
sudo systemctl start node-infra-node-a.service
sudo ./bin/node-infra-ctl status --name node-a --json

sudo journalctl -u node-infra-node-a.service
sudo podman exec node-infra-node-a journalctl -u node-conductor.service
sudo systemctl stop node-infra-node-a.service
```

Quadlet 从源文件 `[Install]` 段生成开机启动关系。`install` 将宿主工具和钩子固定在
`/opt/node-infra/releases/` 下的版本目录；安装新部署包不会替换其他实例固定的工具。
组件原生配置与宿主实例记录分别维护。

`check` 验证启动输入与未完成恢复。`status` 报告容器、外层服务、各项检查以及
`recovery.pending/error`，并单独提供 `ready` 结果。两者满足其成功条件时返回零，
检查失败/未就绪时返回一。容器运行或 Connector 控制 socket 存在，并不能单独证明
有可分配的执行槽位或沙箱流量正常。完成真实节点就绪和所需业务验收后再接入负载。

## 直接使用 Docker 开发

使用相同的不可变镜像和原生配置路径。短时入口识别 Docker/Podman，验证私有 cgroup v2
委托，在缺少时准备私有 bpffs，保护全局 `/proc/sys` 和 `/sys`，随后 exec `/sbin/init`。
它不绑定可写的宿主 cgroup 树，也不引入 supervisor。这是受信管理员的 privileged 系统
容器，不是租户隔离边界。

将 `IMAGE`、`CONFIG_ROOT` 和 `DATA_ROOT` 设置为所选镜像与已准备的绝对路径，包含
四个 `conf.d` 目录和 `manifest.yaml`：

```sh
docker run -d --tty --name node-infra-dev --pull=never --privileged \
  --cgroupns=private --network=host --cpus=4 --memory=6g --memory-swap=6g \
  --tmpfs /run --tmpfs /run/lock --tmpfs /tmp:exec --stop-timeout=420 \
  -v "$CONFIG_ROOT/node-conductor/conf.d:/etc/node-conductor/conf.d:ro" \
  -v "$CONFIG_ROOT/node-proxy/conf.d:/etc/node-proxy/conf.d:ro" \
  -v "$CONFIG_ROOT/node-telemetry/conf.d:/etc/node-telemetry/conf.d:ro" \
  -v "$CONFIG_ROOT/connector-vswitch/conf.d:/etc/connector-vswitch/conf.d:ro" \
  -v "$CONFIG_ROOT/manifest.yaml:/etc/node-infra/manifest.yaml:ro" \
  -v "$DATA_ROOT:/var/lib/node-infra:rw" "$IMAGE"
docker exec node-infra-dev /usr/libexec/node-infra/node-infra-runtime health
docker logs node-infra-dev
docker exec node-infra-dev journalctl --no-pager
docker stop node-infra-dev
```

bridge 模式将 `--network=host` 换为 `--network=bridge`，发布
`-p 127.0.0.1:23000:3000 -p 127.0.0.1:23001:3001`。三个实例使用独立名称、数据与配置
目录，以及 `23000/23001`、`23010/23011`、`23020/23021` 三组端口。容器 bridge 联网不
代表沙箱获得 NAT。外层额度约束管理进程、资源池与 VM 后代；原生池预算预留管理空间，
原生 CPU/NUMA placement 语义不变。

镜像停止信号为 `SIGRTMIN+3`，运行器的 420 秒预算覆盖内部有序停止，生产外层 unit
另为恢复钩子预留时间。TTY 将 systemd console 接入 `docker logs`。privileged PID
namespace 中的正常 halt 可能返回 130，需同时检查网络 cleanup 完成日志和实际资源结果，
不能只看退出码。强制停止与正常内部清理是不同结果。
`node-infra-ctl health --runtime docker --container node-infra-dev` 仅适配内部健康入口；
`describe` 和 `check` 同样可用。这条 Docker 路径不要求 `node-infra-ctl install`。

<a id="native-egress"></a>

## 启用原生 Guest 出口

当节点上的 Guest 或镜像 Build 需要出网，并希望 Connector 负责 Geneve 解封装、ACL 与 NAT 时，使用此路径。镜像已经包含 `connector-ctl` 及同目录的静态 `connector-vpp`，不需要另装 VPP、配置 plugin 路径或部署逐沙箱注册服务。保留默认管理提取以承载 MMDS/Proxy；egress 是独立流量路径。

### 1. 准备站点网络与容量

使用配置化站点实例，不使用 `quickstart` profile。从匹配部署包的 `examples/local-egress/` 开始。网络所有者需要提供保留的 `egress` 命名空间，其中已有专用、接通且为 UP 的 `egress-uplink`，并具备可达的上游 next hop。不要在 Linux 配置 VPP 网关/SNAT 地址，也不要对这些地址另做 Linux SNAT。此处前提是站点分配的网络资源，不是让用户移走管理接口或承载宿主默认路由的接口。

不使用 `link.json` 的独立 Gateway 与 Worker 共用主网络命名空间。请为两者的专用接口分配不同设备。本地托管 pair 在不同网络命名空间内可以使用同名设备。

实例预算应同时容纳网关、Node 资源池和管理服务。示例网关声明 `heap_size: 4G` 与 `stats_size: 1G`；Quick Start 的整节点 6 GiB 体验预算不是网关/Builder 的容量建议。按工作负载设置每个 Area/Pool 面向每个 outer access 的 `max_connections`、CPU 和内存。外部 uplink MTU 必须与 `gateway.yaml` 精确一致，启动时会检查。

### 2. 安装相互匹配的配置

将 `90-transit.yaml` 复制到已有站点 Connector `conf.d` 目录，将 `gateway.yaml`、`area7.yaml` 和 `link.json` 一起挂载到 `/etc/connector-egress`。相对 `area_files` 在 `gateway.yaml` 所在目录解析。交付示例中的以下值描述同一组连接：

| 一侧 | 匹配值 |
| --- | --- |
| vSwitch transit | `egress-tx`、`198.18.0.2/24:198.18.0.1` |
| 网关 attachment | `egress-rx`、`198.18.0.1/24`、peer `198.18.0.2`、locator `port` |
| 封装 | `geneve_locator: port`、`geneve_encap_eth: true`，switch `generation_bits: 4` |
| 策略选择 | Area 文件 `vni: 7`；Create/Build 网络请求选择 VNI 7 和网关 `198.18.0.1` |
| 出口策略 | `egress-uplink`，pool 地址 `192.0.2.1`，next hop `192.0.2.2` |
| 节点拥有的 pair | `link.json` 使用空 `owner_netns`、`gateway_netns: egress` 和节点保留的恢复目录 |

节点会预置 TAP。例如，128 个端口的 `sw0` 会在交换机命名空间占用 `sw0-t1` 到 `sw0-t128`。共享 Egress 的宿主恢复目录应归 root 所有，权限设为 0700。`runtime_dir` 和 `gateway_runtime_dir` 应指向同一目录。使用数据卷时，建议选用 `/var/lib/node-infra/gw` 这样的私有子目录。外层清理时不挂载数据卷，部署工具会在建链前确认镜像中也能创建或打开该目录并取得网关锁。直接使用卷根目录时，镜像中同名目录可能允许其他用户访问，导致检查失败。

运行目录和 `owner.lock` 所在的挂载都必须可写。只读卷下可以单独挂载可写子目录。建链前会核对预检时生成的配置摘要。部署配置变更后请重新预检和准备。

使用本地 pair 时，节点会在启动和运行期间检查交换机是否就绪，共享 Pool 也适用。配置 `transit_dev_addr: auto` 时，请配套使用能在 `status.json` 中报告 `local_receiver_lease` 的 Gateway。节点等待当前生效的规则确认交换机的实际租约和下一跳。重载被拒后继续使用上一代规则。

多个 Node 可在独立网络命名空间内复用逻辑 transit/gateway 地址，但每个网关仍需合法的 uplink/SNAT 资源及回程路由。同一宿主的多个实例共享主网络空间时，应在 vSwitch 与 link 配置中为每个 transit pair 使用唯一接口名，或使用独立主网络空间；固定示例名称会在设备清理返回时发生冲突。

将文档示例地址、目的 allow 规则、DNAT 目标和 pool 容量替换为站点真实策略。示例以 deny 结尾，不是放行全部互联网的配置。transit 与 gateway attachment 必须匹配。generation 属于 vSwitch 配置；网关没有 `generation_bits` 参数，也不存在独立的 `TransitMACFencing` 配置开关。

在已有配置化实例的 Quadlet 中添加以下绑定，使用实际宿主路径，并保留其普通配置、数据和恢复挂载：

```ini
[Container]
Volume=/etc/kuasar/node-a/connector-egress:/etc/connector-egress:ro
Volume=/run/netns/node-a-egress:/run/node-infra/netns-inputs/egress:ro
```

直接 Docker 部署则为配置化实例添加等价参数：

```sh
-v "$CONFIG_ROOT/connector-egress:/etc/connector-egress:ro" \
--mount type=bind,source=/run/netns/node-a-egress,target=/run/node-infra/netns-inputs/egress,readonly
```

宿主 namespace 句柄必须预先存在。不要将此本地 transit 示例与独立的 `external-egress` catch-all 提取示例混搭。节点准备流程创建并记录专用 transit pair，不要在节点之外独立运行 `connector-ctl egress link start/stop`。外部网络提供者继续拥有借入的 namespace 和 uplink。Quadlet 按正常的[安装/检查/启动流程](#安装与日常操作)启用；Docker 将挂载参数加到
[站点配置的 Docker 命令](#直接使用-docker-开发)，并在该容器中检查 health。若容器已运行，
先停止，再使用原有专用数据目录和额外挂载重新创建；不要让第二个节点同时使用该目录。
存在 `/etc/connector-egress/gateway.yaml` 时启动网关服务。

### 3. 为工作负载选择 Area

安装 Area 7 不会自动为 Guest 选择它。在 Create 或 Build **注册**请求中，通过 `X-Kuasar-Sandbox-Network`，或 metadata 键 `kuasar-sandbox.network` 中的 JSON，传入网络规格：

```json
{"transit_gateway_ip":"198.18.0.1","transit_geneve_vni":7}
```

[模板教程](templates_zh.md#first-application) 用 `KUASAR_NETWORK_JSON` 保存该值。
SDK 在 Trigger 阶段原样重复发送 Network 头，由 Trigger 校验与注册网络相同；
只包含已注册 `target` 的 Builder 头遵循相同的断言规则。其他仅注册阶段可用的输入
使用独立 Register/Trigger 配方。[创建实例](sandboxes_zh.md#outbound-network)说明普通
Create 的传法。E/S 模板可以保留网络输入，显式当前输入可覆盖它；Image-only 制品不携带
此类 Sandbox 网络元数据。Node 默认配置中没有对应这些请求字段的 `sandbox.network.transit_*` 键。

### 4. 验证真实流量并运维网关

检查节点 ready 与原生网关状态，再在真实 Guest 中分别访问一个允许目的和一个拒绝目的，验证应用使用的协议、DNS 路径和 MTU。Proxy 命令成功证明管理访问可用，不代表出口 NAT 已成功。

在已经配置的实例中操作：下方前缀选择 Docker 的 `node-infra-dev`。使用 Quadlet
`node-a` 实例时，改用注释中的前缀；其余命令在两种容器中相同。

```sh
node_exec() { docker exec node-infra-dev "$@"; }
# Quadlet: node_exec() { sudo podman exec node-infra-node-a "$@"; }
node_exec /usr/libexec/node-infra/node-infra-runtime health
node_exec connector-ctl egress status \
  --runtime-dir /run/connector-egress/local
node_exec journalctl -u connector-egress.service --no-pager
# 修改挂载的 gateway/Area 文件后：
node_exec systemctl reload connector-egress
node_exec connector-ctl egress status \
  --runtime-dir /run/connector-egress/local
```

将 CLI 结果的 `snapshot.configuration_generation` 与 reload 前的值比较，并检查
`snapshot.reload_error`。等待新的观察被保存；发送 SIGHUP 成功不等于策略激活成功。
generation 前进且没有 reload 错误，表示配置已被接受，随后还应验证受影响的 allow/deny 流量。拒绝 reload 时保留最后接受的策略；接口恢复可能需要受控操作。状态文件提供接口、context 与 NAT 观察。只读 [egress status CLI](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress_zh.md#诊断与恢复)，展示保存的快照、文件修改时间及其年龄，不代表网关实时健康。正向流量自动创建转发状态，协议空闲回收 mapping/context，不需要为每个沙箱调用注册接口。pool 容量、超时、reload 和失败行为见原生 [egress 契约](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress_zh.md)。

远端网关由独立所有者运行，按 [Connector egress](https://github.com/kuasar-sandbox/connector/blob/main/docs/egress_zh.md) 配置专用 transit 设备或下文的共享 Linux 上联。节点不拥有本地 pair 时，不配置本地 `link.json` 所有权。已有站点 Linux 网关仍可按下方显式集成方式接入，但普通原生出口不再以这类自建方案为前提。

## 显式外部管理与 egress 网络空间

将每个实际引用的 nsfs 句柄单独只读绑定到 `/run/node-infra/netns-inputs/<name>`，
不要暴露宿主整个 `/run/netns`。例如先在宿主准备外部 `node-a-egress` 的出口设备、
地址、默认路由、转发与 SNAT，再增加以下 Docker 参数：

```sh
# --mount 在源路径不存在时失败。
--mount type=bind,source=/run/netns/node-a-egress,target=/run/node-infra/netns-inputs/egress,readonly
```

对应 Quadlet 绑定为
`Volume=/run/netns/node-a-egress:/run/node-infra/netns-inputs/egress:ro`。
原生 Connector 覆盖片段如下：

```yaml
mgmt_extracts:
  - "mgmt:mgmt0:169.254.169.254/32"
  - "egress:egress0:0.0.0.0/0"
```

数组整体替换继承列表，保留管理项，兜底项放最后。只导入实际引用的名称；提供的占位
文件、错误 namespace 类型或身份变化均失败。未提供外部输入的命名管理平面由实例
私有创建，不支持接管外部 switch/port 网络空间。已应用记录关联 boot/generation 与
真实句柄。实例只释放本地引用和 Connector 自己的 peer/回程路由；外部已有网卡、地址、
默认路由、SNAT 和网络空间句柄仍归调用者所有。

客户网络设置使用原生 oneshot unit 和服务 drop-in，见部署包 `examples/network-extension/`。
示例仅拥有分配给自己的 nft table，运行在网络准备与 Connector 之间，保留基础
Connector `ExecStartPost` ready 步骤。追加的 post-start 失败会使 Connector 及依赖方
启动失败。官方镜像包含 nftables，并屏蔽会清空全局规则的发行版服务；其他工具由派生镜像构建时提供，不在启动时下载软件。

## 可选的网络空间隔离与 transit

两项选择彼此独立，使用同一模板与工具：host 或显式网络空间，均可有/无 transit。
需要隔离时，只将 `Network=host` 改为 `Network=ns:/run/netns/node-a`。
在 `check` 前准备该保留的 nsfs 挂载，启用 loopback，并在任意适用名称的接口上
配置所需入口地址/路由，例如 `ingress0`。路径必须为规范绝对路径且不能含符号链接。
提供适用 DNS 与 `/etc/resolv.conf`；加入网络空间不会创建它们。宿主重启后，先
恢复这个外部网络空间，再启动实例。

任一主网络模式需要专用 transit 时，明确提供原生片段（随包示例为
`examples/transit/90-transit.yaml`）：

```yaml
# /etc/connector-vswitch/conf.d/90-transit.yaml
transit_dev: uplink0
transit_dev_addr: "192.0.2.6/30:192.0.2.5"
transit_dev_mtu: auto
```

所选设备必须存在于主网络空间，有稳定 MAC，并在接管前处于 DOWN。不得选择
仍承载宿主业务的 UP 接口。Connector 将其移入内部 switch 网络空间，清理时将
同一设备以 DOWN 状态归还。缺省/空 transit 不接管或归还设备，不记录虚假设备身份。
宿主负责设备分配；本部署包不管理 VF 或部署 transit 网关。客户镜像 COPY 与
运行期挂载使用同一片段。

若要让 Linux 继续使用已有的 UP 主口，改用以下独立配置。替换 `eth0` 和端口起点，确保从该起点开始、长度为 `num_ports` 的 UDP 端口段由本实例独占。使用 `vni` 或 `tlv` 时固定使用 UDP 6081。

```yaml
transit_dev: eth0
transit_dev_mode: shared
transit_dev_addr: auto
transit_dev_mtu: auto
geneve_locator: port
geneve_port_base: 61000
```

共享模式需要包含该能力的 Connector 和配套 node-infra 镜像。先在主网络空间配置 IPv4 地址、路由及回程。按实际网关选源，并按隧道预算配置 Guest MTU。核对主口现有 TC、CNI 和 NetworkPolicy 的双向实际挂点。重定向命中的包可能跳过后续分类器或常规 Linux 转发链。不得依赖未经过的策略。托管本地 Egress 使用专用 pair，Pool 上联可在网关侧独立配置共享模式。

`link.json` 中的 `gateway` 应指向 Gateway 接入使用的专用接收接口，`mtu` 也要与该接口完全一致。交换机端仍可用 `auto`，接入的 MTU 可以更低。同一网络命名空间内，共享 Transit 的 Worker 与独立 Gateway 应分用上联。即使端口互不重叠，两者也无法在同一接口的同一 IPv4 地址上同时重组分片。同一 Gateway 内的 Geneve 和 Pool 仍可共用上联。

检查实例内进程的文件描述符上限。每个 Geneve 预留端口、每个共享 Pool 的 TCP 端口、UDP 端口和 Echo ID 各占一个文件描述符，还需为重载和诊断预留余量。

网络单元用 `vswitch start --reserved` 初始化共享交换机并持有租约，API 服务异步创建 TAP。至少有一个可用或已使用端口后才能就绪。自动选址时，准备与激活之间 IPv4 集合变化需要重新准备。显式选址只核对指定地址和前缀。状态字段 `transit_dev_addresses` 显示实际持有租约的地址。激活后新增的地址仍可供普通应用使用。

`node-infra-network.service` 持有共享交换机的端口托管进程。重启 `connector-vswitch.service` 保留端口占用。健康检查同时核对主口身份、地址、共享数据路径和网关状态。设备替换或端口托管丢失后，用原镜像清理，再按新设备重新预检。共享主口写入版本 3 的 `shared_transit` 记录，清理不会迁移、关闭或重配主口。老版本会拒绝此记录。切换模式或降级前先停止实例，使用原工具和镜像完成恢复，再替换配置。

托管网关可以保留本地专用 pair，出口复用 Linux 的地址。使用本地 pair 时必须提供外部网关网络命名空间，预检会在创建 pair 前进入该空间只读检查主口。无本地 pair 时检查主网络命名空间。每个借入的网关主口必须是 UP 且恰有一个可用的 IPv4 前缀。健康检查读取真实上联的载波状态，链路恢复后自动复查。网关配置省略上联地址、MTU、Pool 地址和下一跳，指定预留的 `snat_ports`。版本 3 单独记录 `egress.shared_interfaces`，与 `shared_transit` 相互独立。恢复目录在 `connector.json` 旁保留 `egress-<generation>.json`。服务每次启动都核对网关网络命名空间、ifindex、MAC 和 IPv4 前缀。实例强杀后，原镜像进入保留的网络命名空间，按记录的程序和设备身份回收自有过滤器和私有设备对，再释放本地 pair。回收时原主口可保持 DOWN。宿主重启后归档本代网关日志及 Connector 记录，并核验两者的摘要。若配置了本地设备对，还会核对配置、命名空间身份、文件身份和摘要，将对应的 `state.json` 一并归档。身份不符时保留句柄，恢复原设备后重试，禁止仅凭名称删除设备。

Docker 借入 transit 或共享 Egress 时，在第一次启动前显式准备保留句柄。这个路径接受本地
rootful Docker daemon 中完整、从未启动过的容器 ID，使用原生 host 网络。使用专用链路的普通开发仍可使用 bridge。保留镜像正常入口，禁用自动重启/自动删除，并
提供三个恢复绑定。Docker 的辅助容器在 `/run/node-infra-primary` 挂载主网络命名空间句柄，站点卷请避开该路径及其子路径。
使用专用原生 cgroup parent，即使调用方在 `docker start` 后
立即退出，恢复仍可证明旧消费者已经全部结束：

```sh
# 沿用上方配置化 Docker 示例中的 IMAGE 和 CONFIG_ROOT。
name=node-a
run=/run/node-infra/instances/$name
state=/var/lib/node-infra/instances/$name
sudo install -d -m 700 "$run/netns" "$run/bpf" "$state/recovery" "$state/data"
parent=/node-infra-$name
if [ "$(docker info --format '{{.CgroupDriver}}')" = systemd ]; then
  suffix=$(printf %s "$name" | sha256sum | cut -c1-16)
  parent=nodeinfra${suffix}.slice
fi
# 添加与直接启动示例相同的原生配置/输入绑定。
id=$(docker create --tty --name node-infra-$name --pull=never --privileged \
  --network=host --cgroupns=private --cgroup-parent="$parent" \
  --cpus=4 --memory=6g --memory-swap=6g --stop-timeout=420 \
  --tmpfs=/run --tmpfs=/run/lock --tmpfs=/tmp:exec \
  -v "$CONFIG_ROOT/node-conductor/conf.d:/etc/node-conductor/conf.d:ro" \
  -v "$CONFIG_ROOT/node-proxy/conf.d:/etc/node-proxy/conf.d:ro" \
  -v "$CONFIG_ROOT/connector-vswitch/conf.d:/etc/connector-vswitch/conf.d:ro" \
  -v "$CONFIG_ROOT/manifest.yaml:/etc/node-infra/manifest.yaml:ro" \
  -v "$state/data:/var/lib/node-infra:rw" \
  -v "$state/recovery:/run/node-infra/recovery:rw" \
  -v "$run/netns:/run/netns:rw,rslave" -v "$run/bpf:/sys/fs/bpf:rw" "$IMAGE")
sudo ./bin/node-infra-ctl prepare --runtime docker --name "$name" --container "$id"
docker start "$id"
sudo ./bin/node-infra-ctl started --runtime docker --name "$name"
# 正常停止或异常退出后，使用记录的旧 generation。
docker stop "$id"
sudo ./bin/node-infra-ctl recover --runtime docker --name "$name"
```

工具记录精确容器/镜像、本地 daemon、专用 cgroup、namespace generation 和固定的
旧清理工具。恢复按 ID 删除旧的已停止容器后才释放句柄；同名新容器不能重定向清理。
若 daemon 侧 helper create 被中断且结果仍未知，工具保留 journal/句柄并报告不确定
状态。不要删除 pin 或修改 journal 绕过；检查记录的 helper，若 daemon 完成操作后
helper 出现，再重试恢复。如果 helper 始终不存在，同一次 boot 内的恢复可能持续
拒绝：inspect 不存在不能证明待处理的 create 请求已经结束。不存在的 helper intent
只有在 boot 已改变且整个旧运行目录消失后，才能自动退役。

## 停止、恢复与更换实例

完整实例停止会结束其中的运行 VM。平台先停止新放置，并完成所需 Pause/Export。
关闭链停止新任务产生，停止并确认全部 Runner/Builder 消费者退出，然后在实例主
网络空间中拆除 Connector。单独停止 Conductor 不会停止全部独立 runner unit；
组件重启保留其原生恢复行为。

`node-infra-network.service` 拥有 setup 与 `ExecStopPost` 清理，也覆盖部分启动失败。
Connector service 负责进程和基础 ready 步骤。独立 drain unit 停止已应用的全部原生
Runner/Builder 池（含自定义模板），等待真实 cgroup 与 VM 消费者退出。逆序停止为
Proxy/Conductor 等生产者、执行池、Connector、网络清理。组件局部重启不拆 switch 或
停止现有 Guest。只有生产者和消费者均已退出后，才可强制收尾剩余 allocated 记录；
清理失败保留已应用日志。

生产恢复通过短时 helper 在 PID 1 前固定必要网络空间和私有 bpffs。主容器以 `rslave`
接收 pins，内部正常清理拆除对象但保留宿主 pins。旧容器及 helper 退出后，外层钩子
以记录的镜像、工具、generation 和 boot 身份调用同一清理原语，释放自己的绑定。
当前配置不能重定向旧清理目标。旧 schema-1 记录继续使用固定的旧工具与镜像。

安装的外层 unit 保留 Quadlet 的 `KillMode=mixed`。正常停止使用 Podman 的镜像停止
信号和内部有序关闭，让存储 helper 存活至容器退出。conmon 异常退出后，systemd
先杀死剩余实例 cgroup，再执行恢复；这条异常路径会立即终止 Guest。向整个组发送
软信号可能先杀死 FUSE 存储 helper，导致 PID 1 无法完成关闭。恢复在释放 pins 前
仍确认全部消费者已经退出。

SIGKILL、`docker rm -f` 和掉电不能执行内部 teardown。默认无借入设备的 Docker 使用
私有内核对象，业务数据卷不保存活 namespace 句柄。借入 transit 时，需要显式的保留
句柄 prepare/recover 路径保证强杀后准确归还。不能用新建同名网络空间替代丢失句柄。
跨 boot 时宿主单独归档旧日志，不将 JSON 当作活引用。未完成恢复时禁用自动重启。
通过状态和外层日志定位生产恢复失败，修正指出的输入后重试：

```sh
sudo ./bin/node-infra-ctl status --name node-a --json
sudo ./bin/node-infra-ctl recover --name node-a
sudo ./bin/node-infra-ctl check --name node-a --json
```

宿主在准备时核对专用 Transit 的 ifindex 和 MAC，以及各外借命名空间的设备号和 inode。
与预检记录不一致时终止交接。请在服务启动之前保持这些输入不变。首次启动交换机前，服务会再次核对
专用设备的 ifindex、MAC 和 DOWN 状态，然后记录交接。在此之前清理不会操作该设备。
交接后执行恢复仍需确认原 Transit 已归还并处于 DOWN，跨命名空间时 ifindex 可以改变。

特权清理程序在卸载命名空间前通过 `open_tree` 记录底层空文件的身份。若卸载后中断，
重试只会删除匹配的原文件。无法检查或遇到替换文件时，请保留恢复目录以便排查。

恢复检查实际资源结果。不要用同名设备替代尚未归还的 transit，或删除保留的 netns
pins 来消除错误；这些对象标识正在恢复的旧资源。工具管理组件创建的资源，宿主继续
持有主网络空间与已分配设备。

更新时获取并校验目标资产，按需保留业务状态，使用旧输入停止及清理，再安装目标
unit/配置、reload、启动并验证。显式回退使用选定旧镜像与匹配配置，遵循原生状态
兼容规则。镜像更换不转移运行内存，也不改变快照或 migration token 格式。

## 使用发布输入验收

对应 platform 包包含：

- `basic.node-infra-deploy.sh`：默认 host/无 transit 与显式网络空间/transit 部署，
  真实 guest Exec/Proxy/MMDS、cgroup 额度、内存及 E-only 恢复、host 硬退出/helper
  中断、资源保护、冲突和另外两种网络/transit 组合。
- `basic.node-infra-config.sh`：原生分层配置、SDK 扩展和私有服务输入、worker 重建、
  两个实际执行池及部分启动失败收尾。
- `basic.node-infra-lifecycle.sh`：两个运行实例、PID 1 和 conmon 硬退出/恢复、配置变化、
  清理冲突与 BPF 元数据丢失后的重试、重启及停止隔离。

`node-infra-v2` 准备阶段验证同版部署包与两种归档，执行阶段分别导入 Podman OCI 和
Docker archive，要求配置及有序 rootfs diffID 相同。`basic.node-infra-docker.sh` 覆盖
直接 host/bridge 启动、组件重启、真实 Files/Build/OTLP、正常/强制停止、快照、外部
MGMT/egress 的 TCP/UDP SNAT 和失败回滚、cgroupfs、保留句柄的 transit 及三实例隔离。
准备阶段还用所选镜像和预构建 SDK helper 生成仅含 COPY 的客户测试镜像；执行阶段
消费其固定归档，验证 COPY 配置与运行期片段共同生效。Podman 路径使用
交付的工具和模板。guest 与扩展 helper 在正常平台 helper 包中预先构建。测试只创建
自己的网络空间、设备和状态；收尾失败保留输入并报错，不在系统容器旁另起替代服务。

在 workbench system 模式或目标宿主中，使用公开 E2E runner 的
`--include 'basic.node-infra-*.sh'` 选择用例。缺少输入或能力会明确失败。报告原生架构、
运行器/内核版本及实际通过、失败、跳过的测试；每个支持架构分别提供 KVM 证据。
准备和运行命令见源码[测试快速开始](https://github.com/kuasar-sandbox/kuasar-sandbox/blob/main/test/QUICKSTART.md)，
应用集成契约见[原生 App 文档](https://github.com/kuasar-sandbox/orchestrator/blob/main/docs/extensions_zh.md)。
