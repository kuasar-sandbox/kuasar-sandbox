[English](ci.md) | [简体中文](ci_zh.md)

# 持续集成

本文维护跨仓源码准入、选择、执行和验证证据。组件贡献指南引用本契约；平台部署见[部署](deployment_zh.md)，发布事务见[发布](release_zh.md)。

## 1. 公开调用方与受信任控制

平台仓维护 `ci-entry.yml`、`integration-tests.yml` 和 `integration-architecture.yml`。
组件 PR 保留 `ci-entry.yml@main` 薄入口，由 GitHub 在每轮固定框架版本。
所有 job，包括 admission、协调、发布、finalize 和 cleanup，都在分配 runner 前检查可信事件中的实际调用仓库：

```yaml
if: github.event.repository.visibility == 'public' && github.event.repository.full_name == github.repository
```

公开的 reusable workflow 提供方、候选输入或 companion 不能授权 private/internal/未知调用方。
非公开调用不分配 job，也不构成成功验收。六仓 PR CI 的 ARM E2E 仅使用 GitHub 托管 Runner。
聚合发布验收可依据可信 profile 政策，为能力匹配的 ARM 补充 E2E 分组分配 Runner。接入及运维资料见 [ci/runner](../ci/runner/README_zh.md)。

组件 PR 和平台 Fork PR 使用可信主干上的 `pull_request_target` 工作流，目标分支为 `main` 或 `release/vMAJOR.MINOR.x`。所有公开 Fork 和上游分支的 Ready PR 都会自动运行 CI，无需检查作者的组织成员身份。
准入阶段核对当前 PR、来源仓库的公开状态、base 和 head SHA，以及合并提交的两个有序父提交，并向该合并提交写入 `kuasar/ci-exact-head=pending`。Draft PR 延后验证，存在合并冲突的 PR 无法通过准入。

平台同仓 PR 使用 `pull_request`，在精确的两父 merge commit 上调用本地 reusable workflow，使框架变更在合入 main 前验证自己的 prepare/run 合同。
源码、build、prepare 和产品执行只接收只读 job token，不继承 App secret。所有选中阶段（包括源码/UFFD 和性能）均必须通过，integration result 才能成功。
draft 不分配产品 job。组件和 fork 调用方保留既有可信 admission/finalize。

必需的 `ci / finalize` job 汇总平台 PR 的完整结果，并在成功前复核当前 source set。它只使用只读 API 权限，不需要独立的 commit-status 发布器。

Admission 失败或 Draft 延迟执行时，可信 finalizer 不得成功结束。除 PR 元数据和 integration commit 的有序双亲外，还会重新读取主候选目标分支 ref，避免缓存的 PR 响应让旧 base 被误验收。可信 finalize 还复用当前 source-set 校验器比较有效 companion 声明；无关正文编辑不会使候选失效。每个已选择的源码/架构阶段都必须实际成功；Actions 的 skipped 或 neutral 状态不是产品验证。服务端 required-check 配置与工作流结果是两个独立控制点，需要一起核对。提交与更新 PR 的步骤见[贡献指南](../CONTRIBUTING_zh.md#ci-准入与外部贡献)。

App key 和短期控制 token 只进入受信任的 admission/finalize 与发布控制 job。
产品/helper 构建、源码检查、prepare、E2E 都不接收 App key，候选代码在新的公共 job 或补充 E2E 分组所属的新 Workbench 实例中执行。
公开发行源码按所选 Tag 获取；候选分支/PR ref 按自动观测的身份准入，并通过固定运行 artifact 传递。checkout 不保留凭据；Actions token 只用于可信 API/下载步骤。
publish 使用独立 job 和写权限。

跨仓原子变更沿用双向 companion 标记：

```text
<!-- kuasar-ci-companions
kuasar-sandbox/orchestrator#227
-->
```

一个 PR 最多一个标记，每个允许的仓库只能出现一次。配套 PR 必须公开、Open 且 Ready，来源分支可以位于公开 Fork。
CI 根据当前 PR、目标分支及合并提交的两个有序父提交，核对上游 PR 的 head 和 merge 引用。
admission、执行前解析、finalize 均复核。主 PR 的状态不能代替 companion 自己的实际调用方验收。
标记文本编辑需新 head 或 draft-to-ready 事件；合并前核对本轮 plan 与当前标记。
已合并 companion 从后续 PR 标记移除并重跑。只有全部所选阶段成功且精确源码集合仍未变化，
finalize 才能成功；skip/cancel/failure 不能成为合并依据。

## 2. 精确基线与受影响产品

产品影响选测也包含消费者：accelerator/runtime 改动若重建 `flatten-ctl`，增加 telemetry 用例；sandboxer 库改动若重建 `node-ctl`，增加 `orchestrator.resource-*`。这些用例使用 plan 固定的测试 owner revision 和匹配能力的 lane，不另选 main。需要原子验证的测试脚本/依赖修复使用上文双向 companion 声明，明确联合候选源码集合。

`source` 模式从受信平台基线读取清单。`main` 使用 `releases/daily-preview.yaml` 及其显式前驱，维护分支使用 `releases/release.yaml` 及其显式 Stable 前驱。在 `release/v0.2.x` 上，若 0.2 线 Preview 去掉预览后缀后的版本号高于清单中的 Stable 版本，CI 先尝试该 Preview 及其显式 `previous_preview_version`，再尝试两个 Stable 选项。只有版本缺失或仍为草稿时才回退。已发布版本的身份或资产校验失败会终止选版。

所选聚合 Tag 自身的 manifest 固定六个发行单元版本；GitHub Release/asset ID、精确名称、大小、摘要与状态固定本次使用的包，不读取历史验收记录。

普通源码 PR 的非候选产品、测试和 helper 保留该聚合选定的 owner Tag；main 清单后续推进不能重新解释旧版本。已准入候选与 companion 继续按原有产品及消费端覆盖规则叠加。新组合在发布前通过独立 exact-assets 验收，runtime 与 kernel 保持独立。

基线或 ARM 资产缺失时明确失败并要求初始化。不会拼接组件 Latest，也不会回退全源码构建。
历史 AMD64-only 发布仍是合法历史发布，只是不满足双架构基线。
见 [首次 ARM 初始化](release_zh.md#first-arm-initialization)。

按候选/companion 与基线源码的实际产品输入差异，通过小型显式映射选择 Go/native 产品及必要链接/内嵌产品。
accelerator flatten 改动进入 `flatten-ctl` 和实际内嵌它的 runtime；`sandbox-init` 改动进入被测 runtime。
runtime 与 vmlinux 保持独立源码身份，kernel 继续复用已有 Makefile 输入投影。
orchestrator 的 `app/`、`config/` 是产品输入；文档或测试专属变化不选择组件产品。

build 可获取 local Go replacement 所需的精确库源码，但不会因此重建所有 sibling 独立 CLI。

tarstream 载体变更还会使用选定的 accelerator 源码重建 `sandbox-ctl` 和 `node-ctl`。新编码载体的读取端必须链接同一库输入；这不会选择 sandboxer 的存储功能或改变其源码版本。

sandboxer 库变更同样会重建 `node-ctl`，因为其管理和发布路径需要读取 Checkpoint 元数据；orchestrator 的源码选择保持不变。工作集测试将 raw ext4 镜像作为 `diff_template` 输入，并保持活动 `diff` 输出尚不存在；恢复时由已捕获的磁盘图创建输出。新建活动文件遵循选定的加密策略，因此本地 `off`/`auto` 耗时对照包含活动文件和载体的成本。

未修改产品的 hash 必须等于下载基线；候选产品 hash 必须等于本轮真实 build 输出。
不要求任意旧编排源码重建与基线天然字节相同。 Guest init 身份按已校验 Runtime 内嵌载荷核对；候选 init 必须进入该载荷，未变基线 Runtime 则保留原内嵌字节。

### 大型下载之前的文档、发布清单与工具脚本验收

源码 PR 解析比较主仓和每个已准入 companion 精确 base、head 与 integration 提交的完整 Git 树，同时检查 base→head 和 base→integration 的差异。分类独立于已发布版本基线，较旧发布基线中的无关变化不会把本次文档或源码测试修改扩成产品 E2E。

| 通道 | 允许的修改 | 必需检查 | 产品 build / prepare / E2E |
| --- | --- | --- | --- |
| `docs` | 六仓各目录的普通 Markdown，以及固定的人类归属 NOTICE | 修改文档及受影响的反向引用 | 跳过 |
| `manifest` | platform 两份维护发布清单，可混入文档 | 既有发布计划与已发布输入验证 | 跳过 |
| `tooling` | 既有 CI/发布工具与 workflow 语法白名单 | 精确 head 与 integration 上的改动 blob 解析 | 跳过 |
| `source` | 已支持的单测/脚本测试、明确列出的测试夹具，以及文档选择/装配输入 | 私有 Workbench 内实际源码测试；按需实际文档交付检查 | 跳过 |
| `checksums` | Runtime、Sandboxer 或 Orchestrator 单仓候选，仅向 `go.sum` 新增受管 Stable 模块校验和 | 已发布依赖身份、公开校验和与只读核心 Go 编译 | 仅编译核心 Go 命令；跳过 native/prepare/E2E |
| `full` | 产品代码、配置、依赖、真实 E2E 用例及运行库，或任何不能准入的输入 | 既有产品与源码验收 | 保留 |

`checksums` 仅适用于 `guest-runtime`、`sandboxer` 和 `orchestrator`，不接受 companion 或混合改动。base→head 和 base→integration 均只能修改 `go.sum`，且 head 与 integration 的校验和 blob 必须相同。已有校验和记录及其顺序保持不变；新增记录只能对应未修改的 `go.mod` 已声明的受管 Stable 精确版本。验证器先确认这些依赖已有完整的 Stable 发布，再通过公开 Go 模块代理和校验和数据库验证新增 hash，随后以 `GOWORK=off`、`-mod=readonly`、`CGO_ENABLED=0` 解析受管模块构建列表并编译候选的核心纯 Go 命令，保持候选模块文件不变。其他改动保留正常 CI；checksum 验证失败不能修补候选，也不能回退到 workspace。既有必需检查、结果汇总和最终发布验收继续保留。

文档范围包括根目录指导、贡献/安全说明、workflow 模板，以及源码、示例和构建工具旁的 Markdown。`fixtures`、`testdata` 下的 Markdown 作为测试输入，仅说明性的 `README{,_zh}.md` 除外。orchestrator/runtime 固定 rootless-containers NOTICE 仍属于人类归属说明，任意 notice 路径和上游许可证载荷不属于文档。文档必须是普通 `100644` blob。未知仓库、不安全路径、symlink、截断树和空差异不能获得轻量资格，缺失精确身份则失败。

`source` 的独立 Python/Shell 测试入口和明确夹具范围由 `ci/integration/source_lane.py` 维护，包括顶层 `test/e2e/test_*.py` 契约测试，以及不会进入交付运行输入的 `test_*` 库测试。修改的脚本实际执行入口或发现到的 unittest；未登记的新测试不会仅凭语法通过，在册脚本缺失也不能伪装成删除。platform 变化或其所选源码不同于已验证框架时，执行完整 CI/发布夹具；否则组件改动只保留消费所选组件输入的制品读取器及发布源码兼容性检查，不重复未变化的平台夹具。组件 Go 测试、共享 fixture 或源码门禁入口修改仍选择完整组件门禁。仅修改独立测试脚本时，执行这些脚本及其声明的 fixture 父套件，不重复整个 owner 的 unit/race/vet 或无关原生依赖、helper 构建；混入 Go 测试或共享 fixture 修改时恢复完整组件门禁。仅改文档的 companion 不会选择无关 Go gate。修改仅限平台测试脚本与文档时，完整 CI/发布夹具和变更测试入口仍执行，但不选择未变化的平台原生 helper 配方；混入实现、工具或共享 fixture 修改时，以及完整产品计划和聚合验收中，保留原有配方范围。只有性能测试输入发生变化时才执行相应特权契约。

当前 full 源码计划以 resolver 已选择的 owner 决定组件源码门禁。仅平台改动保留平台契约与产品/E2E 选择，不重复未变化组件的 unit/race/vet、发布测试和 helper 构建。组件候选、companion 和变更的发布 Tag 仍保留对应 owner 门禁；显式依赖切换保留全部 owner。历史计划和聚合验收维持原有范围。即使仅修改 Connector 或 Accelerator，平台仍物化固定版本的 Runtime 归档读取器；这项读取器输入不选择 Guest 源码门禁。

五个组件根模块的普通 Go 单测，只有当前 Linux/amd64 源码环境能够实际选择时才走 `source`。不支持的架构后缀/构建约束、Go 忽略的目录、嵌套模块及执行真实产品验收的测试保留完整流程，例如 `workbench/test-release.py`。需要参数的源码测试 helper 通过既有上层 suite 创建并传入真实夹具。普通产品 `.go` 文件即使看起来只改注释，仍作为产品输入。

guide 输入声明、迁移元数据和明确列出的文档装配/打包/消费实现也走 `source`。可信分类使用实际解析器验证声明；私有源码 gate 再使用六个固定源码版本，真实装配并归档选中文档，检查导航和代码围栏保真，并将提取的中英文安装命令与源文件逐字比较。该检查不执行安装命令，也不启动产品 E2E。

真实 `test/e2e/cases/` 脚本、运行库及其 requirements、harness 入口、产品 helper 输入和 demo 运行输入优先于类似测试的命名或宽泛 tooling 白名单，保持 `full`。产品文件、`Makefile`、Workbench 实现、构建输入声明和 runner capabilities 同样保留 full。主仓或任一 companion 混入上述修改时，full 优先。source scope 不能承担依赖切换验收；`exact-assets` 发布验收始终保留完整产品检查。

其余 `tooling` 白名单由 `ci/integration/tooling_lane.py` 维护，包括 CI/发布 Python 和 Shell、workflow/action YAML 与 action JavaScript、组件发布工具，以及明确共享 helper/publisher 路径。脚本可为 `100644` 或 `100755`。Python 编译后丢弃代码对象；Shell/JavaScript/Go 仅解析语法；YAML 使用安全解析器并检查基本结构。宿主检查不执行候选代码。tooling 语法通过不代表单测已运行；识别到的测试修改进入 `source`，其他工具修改仍需相应单测或契约结果供检视。切换数据使用可信结构解析器，只有后续产品运行读取可信 base 时才能生效。

分类政策和检查代码来自 platform 可信基线；存在 platform companion 时使用其 base。候选不能将自身加入白名单，首次实现 PR 按旧可信 base 验证，新政策在正常验收后生效。分类先于基线资产、源码归档与构建环境下载。source 通道保留固定执行器/源码传输及隔离 Workbench 来执行真实测试；计划绑定主仓和 companion 的精确 integration SHA、角色及 head/merge 差异并集，不能替换为旧发布版本的测试。

共享 `ci/check_docs.py` 检查 UTF-8、本地链接和锚点、双语互链与英文默认，已有英文单语文档仍合法。检查修改文档及引用已重命名、删除或修改目标的未变文档，不将无关文档债务扩入本次检查。外部访问和翻译完整性仍需人工验收。

清单检查在精确 head 与 merge 上使用现有发布解析器读取两份维护清单，检查字段、unit tag、Stable/Preview 版本、前驱顺序、双文件一致性和维护线归属。复用现有 aggregate reader 验证声明的已发布前驱及已经发布的当前选择。历史 AMD64-only 前驱保留原 x86 验证范围，该比较引用不能作为双架构基线使用；已经发布的当前选择及新声明的 Workbench 发布仍要求完整架构和资产。已发布组件使用现有精确 tag/Release/双架构资产检查。已发布 Tag 作为成品复用，不审核正文中的源码或依赖 marker；新构建仍固定本次依赖，并进行最终组合验收。新组件 tag、等待发布的 tag 或 draft 明确记录为待满足发布前提，并保留发布源分支与所选依赖。复用尚未发布的依赖时，记录待执行的链接输入核验。后续发布 coordinator 仍负责冻结未来源码提交并满足这些前提。这是发布计划验证，不表示未来组合已经通过 E2E，也不会在此触发组件发布。

原 finalizer 仅在成功轻量证据匹配当前精确源码集、可信政策、run 和 attempt，且重新核对当前 PR/base/head/companion 准入后，接受有意跳过的重任务。source 通道还必须提供匹配精确计划、命令、测试版本和本轮成功 Actions 生产任务的证据；有意跳过产品任务不能替代失败的源码测试。checksum 通道还必须提供当前 run 和 attempt 的成功编译证据，并绑定相同分类结果与已发布依赖身份。缺失、取消、失败、空或过期证据不能通过。证据保留清单计划、已发布身份与待满足前提。aggregate 的 `exact-assets` 始终保留完整 E2E 和 Workbench 验收。宣称收益前须记录真实 `docs`/`manifest`/`tooling`/`source`/`checksums`/`full` Actions 时间。回退恢复完整调度，不放宽准入或必需检查。

`source` 运行失败后使用 **Re-run all jobs**，为新的 attempt 重新生成分类和计划证据；复用旧 attempt 的分类证据会被明确拒绝。



Go EROFS runtime 的 bundle 只需包含 init、envd 和 flatten-ctl，新的聚合制品
不再收集 mkfs.erofs。历史归档仍可保留该工具；旧 runtime 继续要求其内嵌工具
与选定的外部二进制逐字节匹配。可信读取器依据 flatten-ctl 中链接的外部
go-erofs 模块记录选择合同，无须执行该二进制或安装 Go。宿主 runtime 打包、
独立 fsck 及原生对照测试仍保留所需工具。

### 按能力分配 E2E

计划 schema 4 将应执行用例选择与执行位置分开。它从六个已选 owner 源码树发现头部声明，
固定用例摘要、需求、可信 `ci/integration/runner-capabilities.json` 配置及摘要、
执行器镜像 ID、run/attempt 和确定性分组。schema 2/3 的旧计划与已发布结果继续保留
原 ARM 选择范围和 Workbench 资格含义。

新的源码 PR 计划记录 `runner_policy: pr-hosted-arm-v1`。ARM 仅选择全部需求均被已启用
GitHub 托管 profile 支持的用例，其余 ARM 用例连同能力需求记入计划的 exclusions。
该范围适用于六仓及其维护分支。执行矩阵和必需结果集合使用同一份过滤后选择。
缺少此标记的历史计划沿用原范围。聚合发布的 `exact-assets` 计划采用完整能力分配，
包括 ARM 补充分组。

profile 声明架构、Runner 标签、执行器、资源预算、优先级、启用状态以及每项能力证据。
`supported` 可满足需求，`unsupported` 表示已知缺口，`unknown` 两者都不代表。
所有需求均满足后，优先公共 Runner，再按优先级及 profile ID 确定顺序。
每次补充分配必须记录**每个**已启用公共候选至少一项必需能力已知不支持。
在选定范围内，公共候选只有 unknown 时阻止分配。资源禁用或不可用不会使必需用例变成可选。
用例元数据不能指定标签、镜像、命令、优先级或凭据。运行时专用容器不支持 `systemd`、`journald`、`podman` 或 `quadlet`，
即使其宿主支持也不能满足该需求。

分组依据 profile、suite 和有效运行环境生成，互斥并集必须等于 suite 选择经过计划中的
PR Runner 与带凭据 OBS 排除规则过滤后的用例。公共 build、helper、prepare、source 和 performance 的分配
保持不变。source 与 exact-assets 模式都在公共侧一次准备所有分组的并集。
prepare 导出已经构建的运行时镜像并绑定压缩归档摘要；执行前验证归档和镜像配置身份，
再加载镜像。执行分组不重建产品。

补充分组使用现有 Workbench system launcher。宿主 Actions 步骤校验并传输固定输入，
随后在所属实例中调用现有公共 E2E 入口。storage、snapshot 和 ARM image 分组继续使用
嵌套的运行时专用容器，不含编译器或组件源码树。每个分组使用新的下载、prepared、结果
临时目录及唯一 Workbench 实例名，复用自托管机器时也不继承旧任务文件。诊断上传后清理
所属任务文件。Runner 凭据和宿主 Docker socket 不挂入 Workbench。能力启动检查发生在有效运行环境中，结果绑定实际 Runner 名称、系统、架构、
环境类型、run/attempt、profile/配置、prepared provenance 和执行器镜像。
架构及最终门禁要求每个非空分组成功；失败、取消、缺失结果或身份变化均不能变成成功。
空组不分配 Runner，也不宣称完成 E2E。部分重跑只复用同一不可变计划和 workflow run
中的成功产物；回执保留实际生产 attempt。新的失败或取消会阻止收集，不能借用旧成功。

现有平台同仓框架 PR 入口使用只读公共元数据，从已准入事件解析 companion 声明。
执行前和最终验收前均使用原有 merge/head/base 与当前分支校验；该入口仍拒绝调用方
直接传入 companion 记录。

所选组件版本必须先携带需求声明。新旧混合源码集明确失败，不能将缺失声明解释为空需求。
完全历史输入保留历史计划路径；基线升级 schema 4 后不能降级需求格式。
启用标为 `unknown` 的能力前，须通过现有 prepare/run 完成实际产品验收，并在可信配置中
补充证据。不增加常驻能力探测矩阵，也不在失败后自动转投其他资源。
联合 E2E 覆盖不会改变 artifact-only 或单实例 native-full Workbench 资格。
参见 [Runner 接入](../ci/runner/README_zh.md#capability-e2e-runners)
和[用例声明](../test/README_zh.md#静态执行需求)。

### 受审的依赖切换

`ci/integration/dependency-cutovers.json` 保存经过明确检视的请求。没有请求指向主候选仓库/PR 时，继续按普通流程选择聚合基线；若已有请求指向该 PR 但身份过期，则失败关闭。仅现有受信 admission **base** 可以启用；候选清单、PR 正文或候选树中的同名文件不能自行授权。每条请求绑定唯一主 PR 的仓库、编号、目标分支及 base/head/integration SHA，以及已经公开完整发布的组件 tag、源码 SHA、Release ID 和完整排序的架构包资产名称/ID/大小/SHA-256 digest。历史 `SHA256SUMS` 条目被忽略，不属于已核验的切换输入。未知字段、重复请求、额外 companion、过期候选、不完整或非公开发布、覆盖候选自身组件均失败关闭。

受信任配置中的依赖切换请求只要指向主 PR，即使候选只修改测试、文档或校验和，也选择完整产品验证。候选身份过期仍由 resolver 拒绝，不得退回轻量通道。

命中的组件来源通过既有 maintained-delta 路径进入候选组合，重建链接/嵌入的消费者并运行完整 owner source gates 与现有架构能力和凭据排除规则下的 E2E。原聚合仍是已验证的二进制基线，新组合不是已验收聚合；独立 `dependency_cutover` 证据记录受信平台 SHA、配置摘要和精确请求，依赖测试来源使用既有 `release` 角色。最终验收除既有实时候选检查外，还复核当前受信分支仍包含同一请求，tag、Release 和资产身份均未变化；无关请求增补不影响它。实现必须先以空配置通过正常 CI 并合入，再单独审查配置启用。新聚合成为正常基线后删除请求；PR head 改动必须重新审查 pin，不能自动改选。

## 3. 两条独立架构生命周期

```text
resolve → x86 build → x86 prepare → 原生 x86 shards → x86 result
        → native ARM build → ARM prepare → 原生 ARM shards → ARM result
        → 独立源码 unit/race/vet 与 UFFD 检查
                                  全部所选结果显式汇总
```

两个架构分别选择原生 Runner (`ubuntu-24.04` 或 `ubuntu-24.04-arm`), 通过 `.github/actions/workbench` 调用已有 Makefile/native recipe. 受信 resolver 每次运行只选择一次已发布且验证通过的 Workbench, 固定两个架构的 registry digest、image config ID 和 framework SHA. 后续 job 核验同一选择、实际镜像架构及 release/source 标签. 普通 PR 仍只构建准入的产品差异和必要 helper. 每条 lane 独立 prepare 一次, 不等待另一架构构建; 所有 shard 和架构结果保留独立身份并显式汇总.

构建复用 `workbench/workbench` build 模式: ordinary UID、只读根文件系统、移除 capabilities, 不挂载宿主 Docker socket 或 KVM. 私有源码位于 `/src`, 受信框架只读挂载至 `/inputs/release`. `HOME=/work/home`、磁盘上的短路径 `TMPDIR=/build/t`、Go/Cargo 状态及 `/build/native-cache` 都属于任务. CPU/内存预算明确传给 Go、Cargo、CMake 和 native make recipe, 不把 CPU quota 当作 `nproc`. 发布凭据留在宿主编排侧; publisher 校验器和 archive readers 使用单独禁用缓存的 Workbench 调用.

继续验证目标 ELF/kernel Image、静态链接和包布局. helper 与打包工具均使用目标原生架构. Workbench producer 直接在原生 Runner 构建自身.

prepare 在组装前校验包路径/类型/权限/归属、摘要、必要产品和 runtime 内嵌身份。
两个架构独立解压。source 模式覆盖六个精确测试 owner 的完整目录，组装为扁平用例目录和按 owner 命名的底层库；
exact-assets 模式直接消费 platform 包中的同一布局。两条路径都拒绝旧 owner runner 和重复用例 ID。
按 owner 记录 test revision，与可信 framework SHA 分开。

FoundationDB `cluster-ctl` 携带固定运行附件：`bin/run-cluster-ctl`、`lib/cluster-ctl` 下的十个私有文件，以及 `share/licenses/orchestrator/native` 下的八个许可与来源文件。可信框架在 `ci/integration/cluster-native-runtime.json` 固定两种架构各文件的 SHA-256 和权限；准入仅将 ELF 依赖和符号版本作为数据检查，不运行产品或候选校验器。源码构建从 owner 的 `bin/<arch>/cluster-runtime` 取普通文件，核验其中可执行文件与本次选中的 `cluster-ctl` 相同，并将全部附件绑定到该产品的源码身份。归档准入、差异组装、公开 prepare 和 node-infra 镜像保留相同附件。启动器不作为单独的 Go 产品。未依赖 FoundationDB 的历史产品仍可作为基线；链接 FoundationDB 却缺少完整运行附件的产品在准入时失败。

新聚合清单只选择 owner/unit Tag。用例、运行库、helper 源码和指南均来自所选 Tag；guest-runtime 跟随 runtime Tag，kernel 保持独立的 vmlinux Tag。解析器对实际干净源码核验 repository、tag、commit 和 tree，并写入 `source-records.json`。SHA 仅是自动来源证据，不提供另一套选择入口。

源码 CI 对现有 PR merge ref 和受信任分支 ref 核验自动观察到的身份，然后通过 `source-inputs.tar` 固定并传递 Git 源码树。构建、helper 和必需源码检查恢复同一输入。非候选 owner 使用所选单元 Tag；候选及 companion 测试即使没有产品差异、所有产品字节复用已发布聚合也仍执行。产品相关输入和独立 kernel 差异投影不变。

helper 配方可用独立行 `# kuasar-helper-selection: positional-v1` 声明支持按需构建。
构建器在 `ARCH OUTPUT` 后传入已准入的 helper 名称，并要求输出恰好包含这些原生二进制。
两参数入口仍为源码门禁和旧调用方构建完整声明。未带标记的配方继续先验证完整清单，
再复制所选文件。源码身份、声明与配方散列、架构检查和制品回执仍为必需项。

对于没有准入候选的 owner，所选 Tag 必须保留已验证基线中的每个用例 ID。缺少用例时明确失败，需要经评审的新 Tag 选择；源码 CI 不得静默缩减覆盖范围。

聚合消费者按所选 aggregate Tag 下的 manifest 确定组件组合，以固定 GitHub asset ID 下载包并校验原生 size/digest。忽略历史正文机器块与 SHA256SUMS，不查询旧 Actions 的 plan、job 或 artifact。仅在本次操作实际需要源码时，才按对应组件 Tag 获取；runtime 与 vmlinux 分别解析，不回退 main 或 Latest。

产品合同为预构建产品 → `e2e prepare` → `<suite>.<case>.sh` → 共享公开入口 `e2e run`。完整文件名就是用例 ID，
首段只能是 `basic`、`storage`、`image`、`network`、`sandbox`、`snapshot`、`orchestrator`、`builder` 或 `telemetry`。
内部 CI shard 按 suite 分组精确文件，plan 在执行前记录所选用例和架构排除项。

Go 构建通过 `ci/integration/go_workspace.py` 统一生成并验证显式模块闭包：sandboxer 使用 sandboxer、accelerator、connector；orchestrator 在此基础上加入 orchestrator；runtime Go 构建只使用 guest-runtime、accelerator。未参与编译的源码不会因位于同一目录而进入工作区。生成器检查 module path、实际本地解析目录和完整 `use` 集合，拒绝额外 `replace`，不调用 `go work sync`，不改写 `go.mod`/`go.sum`。旧 tag helper/source 配方的局部 Go 入口保留这些选择；Envd、versitygw、标准库归档校验器继续隔离，vmlinux 不加入 Go workspace。

source/helper build 从已准入的 owner 声明派生完整 helper 清单和配方，并将契约绑定到输入计划。通用构建器使用固定依赖工作区执行各 owner 配方，拒绝缺失或额外输出。内部二进制名称、包路径和构建目标由组件维护。prepare 校验运行清单、架构、字节和安全权限，提供声明的环境变量别名与 `E2E_HELPERS_DIR`，不执行编译。包含静态无 libc cgroup probe 在内的用例必要能力仍单独检查，不作为完整允许清单。发布包携带两种架构的 helper 及一致的运行清单，不携带来源证明。公共 prepared workspace 仅保留运行字段，本次 CI 结果从当前 plan 获取测试修订。同一更早的 build 阶段按 `test/demo/requirements.lock`
获取 Python 3.12 的完整 Demo SDK wheel 依赖闭包，固定全部版本及 wheel 摘要；发布包携带两种架构的 wheelhouse。prepare 消费这些二进制，
准备 manifest archive、guest flatten fixture、固定 image ID/digest、orchestrator 基础镜像，并仅从本地 wheelhouse 通过
`--no-index --find-links` 和 `--require-hashes` 安装 Demo SDK。wheel 缺失或变化时在安装前失败。provenance 绑定包名、版本、wheel 摘要、lock 身份和安装后的文件树。
它调用与下载发布包相同的公开 prepare 入口，并检查已有产品/测试输入没有变化。Capture helper 测试保留在独立 orchestrator 源码 gate。
工作区包含 `bin/`、`test/`、`fixtures/`、`images/`、材料及 `provenance.json`。真实 Build、flatten、snapshot、publish、restore 仍在聚焦的产品用例中执行。

E2E 只 checkout 可信执行器并下载目标 prepared workspace，执行前后核验全部文件摘要和权限。
它不 checkout 组件源码，不隐式进行产品 Go/Cargo/kernel 编译。
每个 shard 使用短路径、磁盘支持的私有可变目录，socket、direct I/O、Docker 配置、性能状态均在不可变输入之外。
源码依赖的 connector/sandboxer/orchestrator unit/race/vet、真实 pinned-BPF 统计、ENOSPC、Collector/usage harness 回归和 UFFD benchmark 保留为独立必需源码 job。
source 模式 x86 sandboxer/platform 还在独立性能 job 中，用同一组制品保留 A/B/C/D `off/auto × cold/warm` working-set smoke。

Orchestrator 源码协议 v2 分为普通测试、显式 race 用例、数据库、服务和
vet/辅助测试五个独立阶段。race 阶段仅调用一次固定源码入口，只编译含
`TestRace...` 用例的包；普通测试与 race 过滤器互斥，数据库功能验证不再自动
附加 race。旧源码继续使用 v1 解释其原有证据。测试选择辅助脚本属于源码检查
输入，不选择产品构建；最终验收仍要求完整阶段集合及当前成功执行证据。

共享选择器 `ci/integration/race_cases.py` 通过 `KUASAR_RACE_CASE_RUNNER`
传给组件源码入口。维护中的 Connector 和 Sandboxer 入口仅对明确命名为
`TestRace...` 的用例执行 race，普通测试排除该前缀。Guest Runtime 在原有
Make test/vet 配方后使用同一选择器，普通与 race 过滤器互斥。没有用例标记的
旧 Guest 源码保留普通测试，不触发全仓 race。已标记用例、已启动子用例或
已选包出现失败、跳过或缺少最终结果时，race 门禁失败。真实 BPF/native
功能检查保留所需构建上下文与权限；这些条件本身不要求 race。

完整源码门禁在原生 x86 的独立 Workbench system 实例中运行, 包括混合 unit/race/vet 与真实特权检查所需的编译器. 受信宿主从固定准入 artifact 恢复 `plan.test_revisions` 对应源码, 实例接收 `/src` 私有副本, 不接收宿主 Docker socket、凭据或 ordinary 构建缓存. 每个精确测试 pin 的原 owner 脚本与 Make target 继续决定实际检查, 包括已发布的旧布局. 它们在实例内以 ordinary UID 执行, 保留不可读文件及拒绝提权的检查. 源码进程及子进程保留原 Hosted affinity 策略: 按已声明的 `KUASAR_BUILD_JOBS` 预算选择实际允许的 CPU, 同时受实例 CPU quota 限制. 私有 sudo 配置保留原脚本的显式升权, 仅既有 TAP/netns 性能 fixture 通过 `sudo make test-perf-tools` 执行. 该用户仅访问实例自己的 Docker socket, 不修改宿主账号或策略. 真实 `sudo`、systemd、BPF、mount namespace、UFFD 与私有 Docker 保留原参数和断言. 门禁开始前必须成功创建 TAP 与 network namespace. 结果保留 framework/test/image 身份、各命令、退出码及耗时, 失败证据经所属实例清理入口收集. 产品、独立 helper 与发布构建使用 ordinary UID 的 build 模式. 宿主 bootstrap 保留编排及产品执行前提, Workbench producer 继续直接在原生 Runner 构建.

CI 启动已选 prepared case 时直接提供 root 权限和可信工具路径。跨 `sudo` 只传递显式准备的输入（包括私有状态目录）；执行不读取生成的 owner-runner registry。

所有非空 lane 都在没有 Go、Rust、C/C++ 编译器及组件源码树的运行时容器中 prepare。完整 storage 和 snapshot 套件也在该容器中执行，
覆盖非 KVM 和 KVM 合同；适用的原生 ARM image 用例使用相同边界。需要 systemd 的用例在所选原生 host 或 Workbench system 实例中执行。
可信预检和结果记录绑定不可变运行时镜像 ID，以及编译器/源码树缺失的验证证据；零用例静态 lane 不算产品验收。
容器输入只读，可变用例目录和输出目录独立。

`snapshot.read-recovery.sh` 失败时，在 cleanup 前将用例、阶段、失败行及有界固定词表错误证据保留在 job 日志中。诊断保留测试的原始退出状态。

现有 `make test-release-tools` 入口在源码 CI 上下文或任一物化文档存在时，还执行固定源码集的发布验证；此时 `.source-plan.json` 和 `.source-checks.json` 均为必需。入口接受原始 `source` 和 `exact-assets` plan，绑定未修改的 plan ID、干净源码树，并为实际编译的 owner 生成和验证各自的 Go workspace。组件保留所选 tag 身份，候选保留已准入的 ref。对于 `exact-assets`，尚未发布的 platform 源码通过原始仓库、commit 和 tree 绑定暂存选择、固定运行输入、物化回执和 helper 声明。入口先验证这些输入，再串行执行所选组件原有的 `make test-release`；schema 3 及以上的 full source plan 按解析器选定的 owner 执行这些门禁。带 source_scope 的计划根据已准入的变更选择发布门禁和原生配方；platform 候选本身不会额外选择其他组件的源码门禁。旧 plan 与聚合 exact-assets plan 保留原完整源码集约定。入口同时执行所选 owner 声明的原生 helper 配方，校验完整输出，并在 `KUASAR_CI_DIR` 下记录命令、退出码、声明、依赖身份和二进制摘要。执行后源码及 workspace 输入必须保持不变。已发布 helper 只提取运行字段，不查询历史 plan 或 producer 记录。聚合 exact-assets 任务不调度这些重复的源码检查。该原生源码回归不替代各架构构建、prepare 或 E2E 验证。

独立运行 `make test-release-tools` 仍保持平台工具验证范围，未请求固定源码集验证时会明确说明。对已物化的本地源码集，可在所选工具链环境中执行 `make test-release-source-set ORG=<fixed-source-root> RELEASE_CHECK_OUTPUT=<fresh-evidence-directory>`。该显式入口始终要求两份准入文档，不重新获取源码。

### 源码检查分组

当前 PR 入口按仓库职责调度非空源码任务：`owner-platform`、`owner-connector`、`owner-sandboxer`、`owner-accelerator`、`owner-guest-runtime` 和 `owner-orchestrator`。所选 Orchestrator v2 契约进一步明确普通测试、显式标记 race 用例、数据库契约、服务契约以及 vet/helper 检查。各任务保留原命令顺序和 2 CPU/8 GiB 预算，平台文档与 UFFD 检查归入 `owner-platform`。

`run-source-checks.py --group all` 保留为完整兼容入口。可复用工作流以 `source_check_groups: false` 为兼容默认值，`ci.yml` 和 `ci-entry.yml` 选择 owner 调度。新调度不生成 SOURCE A/B 字母桶。旧 A/B 读取器仅保留已有 plan 的语义：A 曾混合平台与多个组件检查，B 曾执行 Orchestrator。下方为历史 rollout 数据，不代表当前 owner 或显式 race 用例策略，也不是恢复字母分桶的建议。

两轮真实 Actions 对照在每轮内使用相同的已选组件源码、用例清单、完整命令和不可变 Workbench 镜像，候选文件树仅调用入口的分组开关不同。两轮都是没有恢复可写源码缓存的全新冷构建，重复运行也不宣称暖缓存。这些首次执行轮次的观测记录最终工作流反馈和总任务分钟，不使用历史命令模型或后续故障/重跑成本。

| 对照（all / A+B） | 最终反馈 | 总任务分钟 | 反馈 / 成本变化 |
| --- | --- | --- | --- |
| [38543260895](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38543260895/attempts/1) / [38543242866](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38543242866/attempts/1) | 37:43 / 25:28 | 99.467 / 104.550 | -32.48% / +5.11% |
| [38549209231](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38549209231/attempts/1) / [38549216882](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/38549216882/attempts/1) | 44:09 / 27:06 | 108.983 / 110.450 | -38.62% / +1.35% |

第二轮分组运行后来的取消属于单独的负向测试，不能用该 run 当前结论覆盖首次轮次的成功测量。这些历史 SOURCE 数据不证明当前 owner、聚合流程或 Workbench 交付契约的收益。

所有支持的调度均将结果绑定精确 plan、完整原始命令覆盖、Workbench 镜像、成功清理，以及当前 Actions 生产任务和产物 ID。各组命令的并集必须恰好覆盖每条已选命令一次。产物名包含 run、attempt 和 group，不覆盖其他轮次。生产任务失败、取消、缺失或重复均阻止最终通过。较早轮次的成功结果仅在仍为该组最新生产任务且匹配当前 plan 时可复用；重跑生产任务后，其旧产物失效。已调度的各组不得共享实例或机器。回退选择 `all`，保留这些检查，不改变发布选择和必需检查规则。

部分重跑时，Actions 可能为沿用的成功任务分配新 ID，但保留原执行时间、runner 和步骤。共享读取器仅在完整执行身份匹配时追溯到最近的前序成功生产者；真正较新的运行中、失败或取消任务仍使旧证据失效。此规则同时覆盖源码组、Workbench 运行组、ARM、暂存输入和验证任务。

### 产品 E2E 与 Workbench 交付契约

产品 E2E 按所选能力和测试主题执行一次。PR 使用 Hosted x86 与 Hosted ARM；聚合发布验收还使用 ARM 补充主机。Hosted x86 与 ARM 补充主机使用本任务拥有的 Workbench system 实例；Hosted ARM 使用已声明的原生能力子集。源码 PR 复用所选已发布 Workbench 版本。聚合验收直接装载本轮 stage 的原始原生 Workbench 归档，在执行前绑定归档字节摘要、镜像 ID、架构与源码版本，不为执行器重建镜像。要求无源码、无编译器的用例仍在已校验的干净子环境中执行。

独立的 `Workbench offline delivery and isolation (x86_64)` 任务负责交付环境本身：导入身份、从空私有 Docker/Podman 状态完成全部离线准备、原生 preflight、本任务网络、隔离、生命周期和清理。结果明确记录计划用例，不再声称第二遍执行产品用例。ARM 不再安排独立的归档与镜像身份任务；发布阶段将原有补充 ARM 产品执行结果绑定到同一 staged 镜像、归档及源码。Hosted ARM 非 KVM 用例保留原执行范围；历史产物级验收和已接受阶段保留原有读取与恢复规则。

发布门禁联合核对这些交付记录与已有产品 E2E 结果：全部普通 x86 用例必须在同一个待发布 Workbench 镜像里恰好成功执行一次，绑定同一 plan、产品摘要和测试源码身份。产品准备与离线准备还必须记录每个所选外部依赖镜像的相同内容 ID；可变标签若解析成不同内容，即使引用名称相同也不能通过交付验收。缺失、失败、宿主原生执行或其他镜像的结果均不能替代交付运行证据。离线准备、隔离和清理仍独立必需。仅修改交付控制器 `workbench/test-release.py` 或 Workbench 双语使用说明不选择原生镜像重建；镜像输入、原生验收驱动和未知 Workbench 输入继续保留原门禁。

新工作流不再提供或生成 Workbench A/B 分组。此前混合多个主题的字母桶会重复完整离线准备，没有独立验收主题。历史 `workbench-groups-v1` 和旧完整结果保留原读取语义与发布恢复校验。恢复只接受一套完整代际的任务名称，拒绝用新旧名称混合掩盖失败任务。

需要在相同源码上重复验收时，聚合 dispatch 还接受 `validation_only=true`（默认 false）。它仍要求 main、精确当前选择及尚未发布的版本，并执行本次必要构建、包验收，以及 stage、正文上限和 registry 输入验证；仅在 registry/Release 写入前结束，并按原到期时间保留本轮产物供失败/重跑测试。它使用 `Validate aggregate <version> @<sha>` 标识和按 run 隔离的 `aggregate-validation` 并发键，使独立的验证运行可与普通发布并存。验证运行（包括旧的 `[validation only]` 后缀标题）不计入活动发布、发布重试、恢复候选或成功发布基线。普通发布与 delete-preview 继续共用 `aggregate-mutation` 锁。验证在归档、发布正文和 registry 输入消费者执行前后均检查版本尚未发布。第二次检查紧邻成功报告之前；如果此时 API 报告 Release 已发布，验证必须失败。这是最后一次 API 观察，并不原子排除该观察之后发生的发布。对照必须使用同一选择，且该选择仍为分支的精确当前 HEAD，发布前计时不能代替真实发布的端到端收益。最终通过正常发布模式完成所选版本；不得仅为取得基准数据而重跑已发布分组证据背后的生产任务。

同一宿主、同一 Docker daemon 内的相同 staged Workbench image ID 只导入一次，首次导入由进程间锁协调。每组仍校验归档摘要、原生架构及源码标签，并拥有独立容器和输出；镜像消失时重新导入。可信 fsck/dump reader 从固定 Workbench 导出并校验工具链源码 pin、许可证和命令能力，不再重复编译；Runtime reader 仍使用原有固定下载。

### node-infra 交付与验收

`node-infra-v1` 聚合合同在原有 `workbench-v1` 资产之外，增加两个原生 OCI 归档和
一个无架构区分的部署包。历史合同保留原有资产集合。node-infra 是主仓交付件，
原有六个组件发布单元保持不变。

CI 仅在聚合发布验收时运行 `basic.node-infra-*`，覆盖 Daily Preview 和 Stable。
各仓库的源码 PR 均跳过这组用例。聚合流水线按架构使用选定的主仓镜像配方、
组件制品和 Workbench 编译的 runtime helper 打包镜像。`exact-assets` E2E 计划
通过公开的 prepare/run 入口和现有能力路由测试本轮暂存的制品。

部署描述绑定聚合版本、组件组合、原生 manifest/config 身份、归档摘要与多架构
index digest。发布保留这些 OCI 字节，验证匿名 registry 回读，并拒绝覆盖冲突标签。
原生 Workbench 验收使用独立且初始为空的 Podman 存储及委托的 Quadlet 服务；
历史 Hosted ARM 的 artifact-only 证据仍只代表原有产物范围；新发布使用已有补充 ARM 产品执行证明镜像身份。补充执行环境可在其所属的
旧 Workbench 内安装 Podman 后执行测试；这一步与待发布 Workbench 的离线验收
门禁分开。交付接口见 [node-infra 部署指南](node-infra_zh.md)。

## 4. Daily 与 Stable

`exact-assets` 仅接受公开平台 aggregate workflow。本次临时 plan 固定所选 manifest 和十五项包：platform、十二个组件架构包和两个 Workbench 镜像包。验收阶段不重建产品或 helper。双架构使用同一批暂存字节执行必要的包结构、安装、启动、组合和 Workbench 检查。聚合重复的组件源码 unit/race/vet 明确跳过并报告 skipped；组件自身与源码 CI 保留正常门禁。

发布核对本次成功结果和暂存字节，再检查 GitHub 上传后的名称、大小、digest、状态以及 GHCR 实际读回内容。Release 正文只读取渠道清单中的人类说明，不发布机器记录或独立 SHA256SUMS。临时 plan、哈希、结果和 stage 不成为 Release 协议。成功 stage 仍在且版本和字节一致时可恢复发布；已公开对象只读确认，冲突拒绝覆盖。

## 5. Native cache

`ci/native-cache/native-cache.sh restore-or-build` 处理:

- guest `vmlinux`;
- guest `envd`;
- RocksDB headers 与 `librocksdb.a`;
- patched `cloud-hypervisor`；
- Connector 的完全静态 `connector-vpp` 可执行文件、原生构建收据及许可证材料。

缓存路径为 `$KUASAR_NATIVE_CACHE_ROOT/v3/<arch>/<component>/<input-hash>/`. Workbench action 通过 Actions cache 传输 native、Go modules/build cache、Cargo registry/Git/material 下载, 实际操作受调用者的 runtime cache 权限限制. key 区分架构、精确候选来源和声明的构建覆盖范围. candidate namespace 绑定实际 PR、companion、产品、测试/helper 与内核输入. 精确 key 和 restore 前缀都区分 helper、已选择的产品集合及各发布单元, 防止不可变的部分缓存占用另一构建范围的 key.

启用缓存的 Workbench action 在恢复后、owner 命令前运行 `go clean -testcache`. 它仅使旧 Go 测试结果过期, 保留编译和模块缓存, 避免恢复的成功结果替代当前 Job 的测试执行. Workbench receipt 记录该命令及退出码; 失败会阻止 owner 执行, 原有清理仍会运行.

Actions cache 的存储和访问属于调用者仓库及 ref, 遵守 GitHub 的缓存规则; 同 key 不会跨仓共享. 默认分支 dispatch 的候选输入仍属于 candidate. trusted cache 写入要求在源码执行前确认干净、精确的公开源码提交属于对应 main 历史, 结论保存在候选挂载之外. 现有受信 main/release 入口在 runtime cache scope 可写时提供写入路径, 沿用现有权限. publisher 可执行文件不消费候选或构建缓存.

聚合 helper 从固定源码 artifact 恢复与产品相同的所选单元 Tag 的干净 Git 源码. Runtime 发布在安装已验证的预编译资产前冻结同一宿主 receipt, 避免把生成的二进制和 notice 当成源码改动. 原有资产验证及实际工具链/recipe 缓存 key 继续适用.

组件 `pull_request_target` job 的 cache 权限为只读. save 尝试可能报告 `cache write denied: token has no writable scopes`, 同时 cache action step 本身仍成功; 这不代表缓存保存成功. Workbench receipt 记录请求的缓存身份及 restore 结果, 不证明已写入. 缓存验收必须核对目标仓库/ref 中真实成功的 save, 再由全新 Job 恢复并验证确切产品和打包材料. 其他仓库或事件下的可写缓存不能替代这条路径的证据.

native key 覆盖 recipe、patch/config、上游内容、架构、实际工具链/ABI 和有效编译参数. 完整 Workbench/image/framework 身份保留在 provenance, 每日镜像标签不单独导致 miss. synthetic import/kernel 默认用户、主机和日期在实际构建时规范化, 显式覆盖仍有效. 固定容器路径保留 Cargo 源码和 linker 身份; 随机任务目录不进入 Actions cache path version. 写入沿用校验和与原子 rename; restore 再核验 descriptor/payload. 正常 miss 按原 recipe 构建, 匹配但损坏的条目失败, 不静默重编或原地修补.

EROFS 写入已切换到 Go 生成器，项目不再维护补丁、mkfs 编译或相应 native cache。Runtime bundle 打包使用 Workbench 预安装的宿主 mkfs；可信读取工具只构建 fsck/dump，不导出 mkfs。旧制品仍可读取。

Envd 保留匹配的 Go workspace 源码上下文. Cloud Hypervisor 保留 patched 源树、原始 build report、linker map、Cargo lock/metadata/source manifests 和许可证; Cargo registry/Git 与已验证的 release-material 下载随 native 条目配套恢复. 恢复后的 package 必须使用这些确切材料通过 validate, 不替换旧证据或静默重编. 材料不完整的旧 schema 产生 miss. 仓库补丁仍来自准入 source set, 独立打包验证器保留访问精确 Git 对象的能力.

同 key 构建和恢复持有条目锁。每组件默认保留最近使用的 4 个 key,且只回收超过保护期并能
非阻塞取得锁的条目。缓存测试入口:

```bash
make -C kuasar-sandbox test-ci-tools
```

## 6. Hosted 前置条件与证据

普通组件/helper 编译、构建期测试与发布打包使用固定 Workbench. 宿主负责源码准入、传输及发布. 受信 EROFS/runtime readers 在单独 Workbench 调用中导出给无编译器的 prepare/E2E job, 后者保留原有运行库及架构/能力声明.

`artifact-x86` 保留 Docker/systemd/cgroup v2/KVM/UFFD/netns/BPF, `artifact-arm` 只提供既定非 KVM 执行条件. x86 VM bootstrap 保留已有每 job KVM udev/group 配置并检查实际 KVM/UFFD 访问. 缺少必要能力或断言失败都会使 job 失败. Workbench receipt 记录镜像获取、预算、命令、退出码、缓存 scope 与 cleanup, GitHub job/step 时间提供 restore/save 和传输成本. 只清理本任务实例; 上传前拒绝越界 symlink 和特殊文件, 保留诊断后删除实例缓存和输出状态.

证据 artifact 使用 `integration-plan-<run_id>`、`integration-provenance-<arch>-<run_id>`、`integration-shard-<arch>-<group_id>-<run_id>`、`integration-architecture-result-<arch>-<run_id>` 和 `integration-validation-<run_id>`。源码组使用 `integration-source-result-<run_id>-<attempt>-<group>`。attempt 并非所有文件名的后缀；应根据结果 provenance 和上文当前成功生产任务的检查确认轮次，不能仅凭名称判断。最终 validation artifact 在重跑时替换。

provenance 记录基线资产、产品来源/hash、精确源码/测试/框架、内嵌载荷、实际工具/native key、helper/fixture hash、权限及既定用例选择。独立 working-set 结果使用 `integration-shard-<arch>-performance-<run_id>`，由 `results/performance.json` 上传；干净环境的 prepare/run 结果记录经验证的运行时环境。结果记录所选用例、退出码、耗时和 prepared provenance 摘要。聚合 cleanup 仅移除大型 build/prepared/stage 传输物，验证元数据保留七天；不上传含测试凭据的原始运行状态。

轻量合同检查沿用 `make test-ci-tools test-release-tools test-perf-tools`，需可信 EROFS readers 与 `KUASAR_RUNTIME_READER`。
组件 release/workflow/fixture 检查保留原入口。开发者 `make test-e2e RELEASE_DIR=... E2E_WORKDIR=...`
封装相同的公开 prepare/run，不编译产品或 helper。源码构建、helper 和性能目标保持独立。
合同 fixture 和原生预检不能代替实际公开标准 runner 验收。

### 制品传输与补充执行器

补充自托管 E2E 从可信 resolve 作业生成的小型同运行归档恢复固定范围的稀疏执行器。Git 将原始 commit、tree 和 blob 对象打包到新仓库，不复制远端配置或凭据；export 属性不能改写或遗漏受控文件。resolve 通过工作流输出传递归档 SHA-256 和预期 Git tree。在执行归档内任何代码之前，启动步骤核验该摘要和精确工作流 SHA；恢复步骤继续核验 commit/tree、全部 Git 对象、受控文件一致性及原有稀疏范围。符号链接、gitlink、特殊权限、超限归档和不安全路径立即失败。固定版本的官方下载 action 启动步骤限时五分钟，恢复限时三分钟；公共托管 E2E 保留原 checkout。这减少补充 runner 上重复的 Git 连接和延迟 fetch，prepared 产品仍使用下述有界本地下载器。

架构作业通过本地 action 下载同一次运行的 artifact。每次尝试从解析元数据之前开始计时，600 秒硬时限覆盖响应头、传输、压缩归档 SHA-256 校验和解压；每次重试都使用新的签名 URL、连接和独立临时目录。首次重试等待 15 秒，此后每次等待 30 秒。如果服务端指定的等待时间更长，且剩余时间足够，下载器会按要求等待。临时故障可持续重试，直到步骤或作业超时或被取消。首次成功取得元数据后固定 artifact ID、生产作业、大小和 digest。认证、证书、身份、digest、归档及未知错误立即终止；仅明确分类的临时传输错误和硬超时可以重试。取消先终止并回收工作进程再清理，整个选择集校验成功后才原子移入目标目录。已准备好的架构包可在所属作业的时限内持续下载。其他下载步骤沿用各自的时限。日志仅记录阶段、尝试次数和耗时，不输出运行时令牌或签名 URL。Node 入口接收 runner 提供的同运行身份并调用 Python 标准库实现，不安装依赖，也不扩大工作流权限。

ARM 八个 Runner 共用的 artifact cache 沿用现有 LRU 和活动下载保护。部署配置将 ZIP 上限设为 32 GiB，文件系统余量设为 64 GiB，为工作目录解包及两个 Docker store 的层和写入留出空间。参数是现有服务的 `--capacity-gib` / `--reserve-gib`，不增加清理服务；仅在无活动传输时重启应用。任务自己的容器、输入和输出继续由原有清理入口回收。

## 7. 首轮覆盖与切换

架构/owner/用例、缺失原因、已执行证据和后续事项集中在唯一的 [首轮覆盖表](ci.md#7-initial-coverage-and-rollout-evidence)。
以下历史 ARM 验收仅选择 accelerator 和 guest-runtime 已有独立非 KVM 套件，其余 owner 当时未选 E2E；schema 4 的能力路由不改写这些历史证据。
ARM VM/KVM/restore/Builder/cluster 同等覆盖、新硬件和全面用例扩充属于后续工作。
已选测试失败不能事后改为 unsupported，整个 ARM job 不使用 continue-on-error。

[聚合 run 35751885794，attempt 1](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35751885794)
已通过两个既定 profile，并从源码/框架 `69c26d2e9d7a494b3463e42c3b8c20ac1119de4f`
发布 [release-v0.1.5-preview.20260922.4](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.1.5-preview.20260922.4)。
发布验证绑定记录 plan `00969ac8d0bd389b78101ece51675c9315ce2d985beaf6c18b36a8169dcc700b`、
各 owner 独立测试 pin、两架构 provenance 摘要和成功 shard 结果。
十四项发布资产与测试时暂存摘要完全一致，匿名读取 SHA256SUMS 验证通过；
六个组件 unit 全部复用，十八组历史 Release/tag/asset 身份保持不变。
x86 的全部六个 owner、独立源码检查和 UFFD benchmark 均成功；原生 ARM 的 accelerator/guest-runtime 非 KVM 套件成功。
标准 x86 使用 `ubuntu-latest`，原生 ARM 使用 `ubuntu-24.04-arm`。逐项 job 链接见同一覆盖表。

[PR #129](https://github.com/kuasar-sandbox/kuasar-sandbox/pull/129)
已在提交 `dea0bc66ae766caf47f3c6684a7f426b79b730ba` 将共用工作流切换到 `integration-tests.yml`，
删除临时 artifact 别名与旧源码编排；组件薄入口仍使用 `ci-entry.yml@main`。
其[合并前必需运行](https://github.com/kuasar-sandbox/kuasar-sandbox/actions/runs/35756663913)
使用旧受信任框架，通过源码 E2E、UFFD 和 working-set smoke。
该源码验证与 artifact PR 验收分别记录：每个真实 caller 均保留实际解析的 framework SHA、
baseline/delta plan、prepared-workspace 执行、两架构结果及适用的 working-set smoke。
[#152](https://github.com/kuasar-sandbox/kuasar-sandbox/issues/152#issuecomment-5786411173) 已记录最终 caller 证据，并于 2026-09-22 按约定的首轮验收范围结案；上述覆盖排除项保持不变。

accelerator、connector、sandboxer、orchestrator 已切为 Public，并读回可见性与匿名源码/资产访问结果。
四组件以及平台、guest-runtime 均已通过各自真实 Public 源码 CI 后正常合入；精确运行链接见上方覆盖表所在章节。
历史测试访问能力的边界已在 [#82](https://github.com/kuasar-sandbox/kuasar-sandbox/issues/82#issuecomment-5765674410) 结案：
对应 fixture 使用每次调用独立的 loopback/本地访问能力，原实例已销毁，复制的 fixture 只会创建独立本地实例。
普通评审和必需检查继续生效。

## 8. 参阅

- [发布规约](release_zh.md)：版本选择、ARM 初始化与资产发布。
- [部署](deployment_zh.md)：运行能力与服务。
- [Runner 运维](../ci/runner/README_zh.md)：既有持久基础设施。
- [测试快速开始](../test/QUICKSTART_zh.md)：开发者 E2E 条件。

Connector Egress 使用 `connector-vpp` 原生产物，固定六个插件及 C 运行库静态链接进一个可执行文件。组件直接构建到 `bin/<arch>/`，包含 `connector-ctl`、`connector-vpp` 和 `vpp-runtime.json`；组件发布包及 prepared 产品在 `bin/` 下保留相同结构。许可证材料位于 `share/licenses/connector/native/`。VPP 遵循既有 `native-deps` 的源码归档获取、摘要校验、补丁序列和构建阶段，完整原生产物通过 `native-cache` 的 `vpp` 组件缓存和恢复，同时保留静态库构建证据及系统许可证材料，缓存键记录所选编译器、链接器及静态库身份。所选 Connector Go 或原生源码变化在两个原生架构选择匹配的 VPP 产品。可信 reader 不执行候选代码，校验可执行文件、收据及摘要，拒绝 ELF 解释器和共享库依赖，并要求系统库依赖列表为空；组件打包将原生输入记录绑定到所选源码。`network.egress.sh` 直接从 prepared 目录验证本地/远端、locator、文件 reload、自动回收及 12288 接入/196608 连接。node-infra 原样复制这些文件。网关配置可省略 `vpp`，Connector 默认从自身可执行文件所在目录定位 `connector-vpp`。既有 Docker 部署用例在所选 Connector 提供 VPP 时验证此默认定位及受管理的网关服务。不包含 VPP 的历史 Connector 归档保留原有合同。
