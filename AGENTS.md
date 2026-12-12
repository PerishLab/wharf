# Wharf

Wharf 是 perish.code 的分发枢纽，位于 Plumb 之上：它负责分发 Plumb，因此不受 Plumb 治理。作业开始前以及交付或关闭 Issue 前必须先阅读组织级交付治理规范 [PerishLab delivery governance](https://github.com/PerishLab/.github/blob/main/GOVERNANCE.md)；本文件仅承载 Wharf 自身的架构契约与仓库级例外。

## Question

在 Wharf 独立承接分发之前，构建产物、发布身份绑定、多媒介推送、渠道指针推进与验证留痕分散在各产品仓库与 Plumb 内部，导致产品自带安装脚本与构建工具链版本漂移、重跑非幂等、跨媒介凭据耦合过宽，以及发布后缺乏可独立复算的内容关联与运行期证明。Wharf 将组织内所有受管产品的发布、静态预览通道（Lane）、Depot 寄存与依赖跟随收敛到单一受控分发枢纽中。

## Responsibility

Wharf 独占以下分发路径与核心对象的生产、验证与记账：

- **Release Ship（`ship.yml`）**：解析显式 marker 调度，生成不可变执行计划与发布快照，按分层矩阵执行依赖、构建、绑定、冒烟与验证工作负载，分发二进制、Deb/OpenWrt APK/OCI/Chart/npm/Cargo/CFWorker 媒介，渲染安装管理器（Managers），推进渠道指针并写入 `distribution.json`。
- **Release Identity & Association**：拥有 `RELEASE.IDENT.V2` 身份段格式与离线绑定转换，以及发布后独立执行的 Linux（v1）与原生 macOS/Windows（v3）构建安装关联证明链和候选包预检（`build-proof`、`native-proof`、`build-candidate`、`native-candidate`）。
- **Windtun Evidence & Version Semantics**：在非稳定发布完成后以三阶段独立作业（准备/执行/裁决）产出公开 Windtun 凭证，维护只读观测 `promotion-prepare` 与受控 `semantics` 元数据留存角色（`capture`/`original`/`adoption`/`transition`/`selection`/`world`/`retain`）。
- **Static Lane（`lane.yml`）**：通过固定 `main` 调度与内部可复用单元（`intake.yml`、`observe.yml`、`deploy.yml`、`dispose.yml`、`evidence.yml`）编排基于 Cloudflare Workers Previews 与定制域名（`lane.<app>.perish.uk`）的静态应用开发预览通道、不可变公开证据与当前状态 CAS。
- **Depot（`depot.yml`）**：作为唯一写入者，从私有收件箱 `perish-wharf-yard` 验真并寄存 `skill`、`changelog`、`scene` 世代对象及 `channels/<channel>/scenes/latest.json` 发现指针。
- **Follow（`follow.yml`）**：经由 WSGI 接收器（`lib/process/follow/receiver.py`）验签并接收 `follow-push` 调度，在一次性隔离环境中运行已发布 `plumb follow` 推进下游依赖跟随。
- **Rehearsal（`manager.yml`）**：在无发布凭据的原生 Windows/macOS runner 上演练安装管理器、Cargo 套件进程边界及指定 RC 库包验证。

## Invariants

### 仓库形态、代码纪律与命名

- `main` 即生产；合并即部署，异常变更直接回滚。
- 严格分层：`scripts/` 可导入 `lib/`，`lib/` 禁导 `scripts/`，脚本间禁互导，`lib/` 无循环依赖；仅 `lib/content/resources.py` 知晓 `resources/` 文件路径；仅 `lib/content/marker.py` 定义、解析与比较 release marker。
- 全仓（含 workflow YAML）禁止注释与 docstring；遵守 Ectropy 级硬上限（单文件 `<=300` 行、函数 `<=4` 参数、嵌套 `<=4` 层、每目录 `<=10` 项、顶层目录下深度 `<=3`）；禁止使用 `resources/check/vocabulary.json` 已占词汇。
- 原子动作在 `lib/` 中实现，早拒绝（`Refusal`）且不感知其他动作与执行顺序；编排与条件由 workflow 拥有。Workflow `run:` 仅允许单条 `python3 -B -m scripts.<name> <action>` 或 `resources/check/commands.json` 逐字登记的机器准备命令；脚本动作与 workflow / `resources/units.json` 双向闭环。
- 参数经 `lib/parameters.py` 与 `resources/parameters.json` 统一解析（flag -> `WHARF_<NAME>` -> `-c <path>` TOML -> 声明默认值；缺失或空值拒绝；凭据形态参数拒绝；未用参数为门禁违规）；决策经 `parameters.answer` 回传 runner 输出，长耗时命令实时流式输出。
- 第三方 Python 依赖须锁定精确版本与哈希；GitHub Actions 仅允许官方 `actions/*` 且在 `resources/actions.json` 按 SHA 与 `runs.using` 锁定，仅接受 `node24` 与 `composite`。
- Workflow 文件名为单个小写 ASCII 词 + `.yml`；人类可读名称统一为 `[<verb>] <object> [<qualifier>…]`（空矩阵跳过时 GitHub 原生显示 `matrix.name` 为唯一例外）。

### 工作负载、计划、快照与分发权威

- **Workload 不可变协议**：键为 `sha256(canonical_json(hash_version, basis, implementation))`（涵盖动作模块、`lib` 导入闭包与所读资源）；按 `basis.json` -> `blobs/*` -> `record.json` 顺序 create-only 写入 `workload/<hash_version>/<key>/`，同键异字节按非确定性拒绝。作业间仅经已记录 workload 交接，不经 GitHub Artifact 交接（仅语义 `world` 准备的 7 文件 artifact 为唯一必选交接；其余 artifact 为 1 分钟尽力副本）。
- **计划与分层矩阵**：plan 作业固化所有条目键与决策至 `plan/<owner>/<repository>/<marker>/<run>-<attempt>.json` 及 `latest.json`，并读取一次 `plumb metadata --json` 作为 `WHARF_DOMAIN` 下发（忽略产品自身的 `rust-toolchain.toml` 与 `engines`；Rust 按 `minimal` profile 安装）。下游作业读取计划并复算 basis，键漂移或被计划跳过均拒绝；跳过通过矩阵缺席表达；消费工作负载的作业须在 `needs` 中显式列出全部上游生产者。
- **依赖工作负载**：Rust 编译依赖独立成 workload（不含 workspace 成员源码与 Cargo 探测缓存），以固定时间戳打包并在单时刻恢复，同锁闭包跨产品共享。
- **发布快照与 Guard 复用**：plan 在一次性隔离检出中以已发布 `plumb lift` 解析稳定包并运行完整 Guard，或复用同仓库同 commit 组合的 create-only 记录 `verified/<owner>/<repository>/<commit>/<digest>.json`，或拉取同 tree PR 的 `guard-runtime` artifact 验真留存；任何漂移均重跑。ARM64 封闭构建与 APK 验证消费计划携带的受限依赖文件材料重构精确树。媒介写入前复核当前稳定解析、确认工具源码未变并保留精确组合。
- **套件与平台选择**：仅在存在受管 `Cargo.toml` / 根 `package.json` 时计划 Cargo / Node 套件；若完整 Guard 已以 `guard/test` 覆盖无 `default-members` 的 virtual workspace（与 `resources/identity/coverage.json` 互锁），则跳过重复 Linux Cargo 套件。无二进制产品显式 `[release].targets` 仅控制其 Cargo 库原生测试平台（跨编译不作原生行为证明）；Windows Cargo 套件经 Job Object 托管子进程并在退出/超时后独立观测清空。
- **分发权威与诊断**：`v1/releases/<channel>/<marker>/distribution.json` 为分发进度唯一权威，由 `[record] distribution` 单凭 release bucket 凭据单调合并（已发布/已完成不回退，异 commit 拒绝）。计划、二进制发布、分发记账与 Depot 角色在首次存储访问前向日志输出无密钥的 `wharf.store.reference/v1` 诊断。

### 发布身份（`RELEASE.IDENT.V2`）与多媒介分发

- **身份段格式与绑定**：源码版本恒为 `0.0.0`，构建产出未绑定可执行文件（`P_BUILD_TARGET`、`P_BUILD_CHANNEL=unbound`），未绑定态拒绝执行业务命令。绑定由单 Linux 作业离线改写 4096 字节无重定位段（段名 `<=8` 字节以防 MSVC PE 截断；拒绝已签名 PE；格式见 `resources/identity/format.json`，`magic` 为 `RELEASE.IDENT.V2`；未绑定态 payload 长度为 0），`digest` 为 `sha256({repository, marker, commit, tree})`；已绑定段仅在完全一致时幂等通过。arm64 Mach-O 绑定后由固定版本 `rcodesign` 执行确定性 ad-hoc 签名，有效性由目标平台原生 smoke 证明（不使用 `rcodesign verify`）。
- **目标与可执行声明**：发布目标固定为 `x86_64-unknown-linux-gnu`、`aarch64-apple-darwin`、`x86_64-pc-windows-msvc`（与 Plumb 互锁）。单 marker 与单 seal 覆盖 `[release].binaries` 全部可执行文件；`[release.binary.<name>]` 可收窄目标或设 `install = false`（仍构建、绑定、冒烟，仅经 placement 分发）。无二进制产品不产生 binary/bind/smoke/validate/deb/seal/channel。
- **Simplex**：`[release.simplex]` 要求存在 `simplex.toml` 与非空 `[release].binaries`，仅支持上述三目标，与 `cargo-<unit>` 互斥；`bootstrap` / `seed` 经 `https://releases.simplex.perish.uk` 或显式 `https` + 64-hex 摘要校验。
- **Debian Placement**：`[release.deb]` 仅限 amd64，Wharf 拥有 `Version`（`vX.Y.Z-rc.N` -> `X.Y.Z~rc.N`）、`Architecture` 与 `/etc` 下 `conffiles`，以 `SOURCE_DATE_EPOCH=0` 单线程打包；`[verify] deb` 在 `resources/build/config.json` 摘要锁定的 `ubuntu:24.04` 中严格 `dpkg -i` 验证后以 `linux-x64-deb` 入 seal，不维护 apt 仓库。
- **OpenWrt Placement**：封闭 APK v3（`aarch64_cortex-a53` / `aarch64-unknown-linux-musl`），原生 `ubuntu-24.04-arm` + `musl-gcc` 构建，验证作业在摘要锁定 OpenWrt 容器以临时密钥验装并拆除；仅发布作业持有 `WHARF_APK_SIGNING_KEY`（或 `_FILE`），签名并核验元数据/载荷不变后将签名 APK、签名 `packages.adb` 与公钥写入不可变对象，经公开回读再条件推进 `v1/apk/channels/<channel>/aarch64_cortex-a53/packages.adb`（禁回退高版本、禁覆写冲突同版本），随后推进 release channel 指针。
- **OCI Placement**：二进制镜像须在推送前验证 `--version` 输出 `<executable> <marker>`（镜像基座 glibc `>=2.39`）；纯附件镜像构建受管源码上下文并须匿名解析推送 tag 匹配本地摘要；stable 别名复制前重复源码发布准入。
- **npm / Cargo / Chart / CFWorker**：
  - npm 仅发 `[release.npm]`，发布前全量预打包，校验 `exports`/`main`/`types`/`svelte`/`bin` 与相对导入并剥离开发期 `source` 条件；发布阶段禁用 lifecycle scripts。
  - Cargo 仅发 `[release.cargo]`，按含 `normal`/`build`/`dev` 及 workspace 继承的完整打包图拓扑排序并拒绝环；写入 R2 静态稀疏索引 `perish-cargo`（`https://cargo.perish.uk/`），`.crate` 按 `sha256` create-only，索引按 ETag CAS 追加且禁改已发版本，自指向依赖省略 registry 标识。
  - Chart 仅发 `[release.chart]`。
  - Release CFWorker 隔离环境变量：工具检查、依赖安装与构建均不含部署 token 与 workload R2 密钥（含 `_FILE`），仅安装阶段经临时 npmrc 持有包只读凭据；准入后仅 Wrangler 子进程获部署 token。
- **Seal、Channel 与 Managers**：发布对象按摘要 create-only 写入且须经公开权威回读；`plumb` 的 seal 额外携带无凭据干净环境中 `release authority --json` 返回的 `guard: {producer, depot}`。渠道指针经版本化快照 + 条件写入推进（不回退）；已封存稳定纯二进制 marker 可在源码、保留、原 Guard、原计划、原验证及对象回读全部一致时跳过重建完成 channel 推进。根路径 canonical managers 仅在 stable 指针指向对应 marker 且全平台字节回读核验后恢复/写入；仅 `plumb` 管理器安装后执行 `plumb configuration install`。
- **源与包只读凭据**：`.github/actions/product` 通过 Wharf GitHub App（`WHARF_APP_CLIENT_ID`/`WHARF_APP_PRIVATE_KEY`）按仓铸造单作业 contents-read token 且不持久化；plan 另铸 `WHARF_GUARD_TOKEN`（actions+contents 只读，不进入 Guard 环境）；pnpm 安装经 `WHARF_PACKAGES_TOKEN` 写入临时 user npmrc 并在测试前删除。

### 关联证明链、稳定调度与预备

- **Linux 关联（v1）**：独立于 Windtun，在完整分发或显式 `proof`/`reference` 重放后由 `build-proof` 执行，不运行产品代码。新工作负载与分发绑定 `wharf.plan.reference/v1`；验证 `ubuntu-24.04` 的 `x86_64` ELF 复绑与确定性 `tar.gz` 成员/顺序/字节，发布不可变证明至 `v1/objects/sha256/` 并条件更新 `v1/releases/<channel>/<marker>/build/linux-x64.json`。`reference` 仅作内容比对，不构成 QA 通过或晋升许可；`build-candidate` 只读检查指定稳定计划，恒输出 `promotion: false`。
- **原生安装关联（v3）**：`wharf.binary.native.association/v3` 与 `wharf.binary.declaration/v1` 覆盖 macOS arm64 与 Windows x86_64，由 `native-proof` 发布至 `build/native-darwin-arm64.json` 与 `build/native-windows-x64.json`。Windows 验无签名 PE 精确重绑；macOS 验 thin arm64 Mach-O 按 `manager/association.json` 与固定 `rcodesign`（私有 HOME/LANG、60s 超时、无凭据）规范重签复现完整字节；管理器以渲染器精确指纹与字节比对证明等价。网络/TLS/读失败归类为 unavailable（保留诊断 artifact，不重试），内容分歧归类为 refused。`native-candidate` 接续 Linux 候选检查，只读不写发布记录。
- **稳定调度与预备**：普通 stable 发布按产品单并发组串行，`queue: max` 上限 100（溢出取消留痕待人工恢复）；调度不构成版本序或跨对象原子事务。显式 `prepare` 执行无发布、无保留的纯构建预备并产出 `wharf.ship.prepared/v1`，需带注解稳定 tag 与已达标非稳定发布精确匹配，已存在发布保留时拒绝预备。

### Windtun 证据与版本语义留存

- **Windtun 三阶段与 v2 服务**：在非稳定分发完成后以独立原生作业准备、执行、裁决。空 `windtun.services` 保持 v1，非空（最多 4 个标准 PerishLab stable peer 的 `linux-x64-deb`）启用严格 v2。执行器无发布写凭据；裁决不跑业务代码并重验运行/尝试/作业/步骤/报告/覆盖/清理。产物写至 `v1/releases/<channel>/<marker>/windtun/attempts/<run>-<attempt>/{intent,result,pass}.json`，`windtun/latest.json` 按准备作业实际启动时间与 run/attempt 条件推进，禁止回落历史绿灯。
- **公共校验向量与观测准备**：当前校验器要求固定在受保护 `main` 的 `resources/check/windtun.json`（`wharf.windtun.requirements/v1`），由 `lib.process.trial.policy.current()` 按固定 GitHub 仓库/组织身份（`1374358737` / `R_kgDOUesM0Q`、`330236468` / `O_kgDOE68CNA`）双读认证。`promotion-prepare` 仅作观测，不持发布写凭据，恒记录 `promotion: false`，非激活门禁。
- **Version Semantics**：受保护 `main` 的 `resources/check/semantics.json` 明确声明未激活。语义元数据角色（`capture`/`original`/`adoption`/`transition`/`selection`/`world`/`retain` 及语义历史检查点）先留存 intent 再 create-only 写入对象并条件更新头指针（首建 `selection` 要求 latest 与 inception 均缺席且仅建一次 inception），最终确认步骤无存储凭据且将对象摘要编码进成功步骤名；除 `world` 准备复用受控快照外，元数据签发器永不检出或执行产品代码。

### Static Lane 与 CFWorker Preview

- **源声明与静态构建**：`[lane.app.<name>].path` 仅限开发期且排除在 ship 之外，拒绝已退役 `[preview]` 与跨配置共享开发目标。静态输出经 `lib/content/static/` 白名单校验（固定无脚本/无外链/no-store 头与受限 SVG/CSS 子集），在隔离 Docker guest（`runtime.py`/`bridge.py`/`workspace.py`，无宿主机凭据/Docker socket，退出强制核销容器）产出内容寻址 handoff workload；`lib/check/locking/` 校验 pnpm v9 lockfile 与 SHA512 完整性（尚未接入普通静态构建）。
- **编排、证据与状态**：`lane.yml` 为唯一固定 `main` 调度入口，全局非取消并发组串行，串联内部可复用 `intake.yml`/`observe.yml`/`deploy.yml`/`dispose.yml`/`evidence.yml`。注册与状态存于 `lane/v1/<repository>/<app>/<lane>/`，公开证据经匿名 HTTPS GET（64 KiB 上限、30s 空闲超时、无重定向）回读 `lane/v1/evidence/<record-digest>.json`，严格遵循「先公开证据、后当前状态 CAS」；仅应用态（applied）且原写入者空闲可推进 revision，dispose 留存 tombstone。Schema3 显式确认与 `lib/process/confirmation/` 独立校验原运行终态与固定历史合同。
- **域感知与 Provider 写入**：强制由受托变量注入 `WHARF_LANE_PARENT_ID`、`WHARF_LANE_SUBDOMAIN`、`WHARF_LANE_DOMAIN_PINS` 与 `WHARF_LANE_BASE_PINS`（无 native-only 回退），校验 100% 惰性 404 基础版本、空路由/空调度、`enabled=false`/`previews_enabled=true` 与双源路由；唯一部署地址为 8 位小写十六进制 `<prefix>.lane.<app>.perish.uk`，不可变读回与当前读回分离。Provider 写入（create/upload/deploy/dispose）受预留额度上限（99 Previews / 99 deployments）、本地 fsync 尝试标记与单次消费保护；`upload.py` 对 200/201/202 响应须集齐精确私有 completion JWT 才允许部署；未知响应输出无密文 `wharf.cfworker.diagnostic/v2` 并保留预留，不重试不回滚。

### Depot、Follow 与显式人工恢复

- **Depot**：`perish-wharf-yard`（7 天过期，写凭据不可触达 Depot bucket）为不可信收件箱，每次寄存重验存在性与摘要；changelog 经最新稳定 Plumb 复验，skill 须含受限 `SKILL.md`，scene 须为非空正规文件树（不执行不裁决测试语义）。世代基线按「自身 standing -> 同 `x.y.z` 最高低版本 -> 最高低 stable -> 建链」选取，未变对象服务端复制，指针经 ETag CAS 写入；scene 另条件推进 `channels/<channel>/scenes/latest.json`。`depot.yml` 是唯一写入者，与 `ship.yml` 凭据和生命周期隔离。
- **Follow**：WSGI 接收器强制 25 MiB 请求体、8s 墙钟、5s 上游 socket 超时（拒多线程与已有进程计时器），验原 webhook HMAC 后以独立用途前缀重签推送摘要并凭 `WHARF_FOLLOW_DISPATCH_TOKEN` 触发 `follow.yml`；未知回执返 503 并依赖宿主日志与 GitHub 3 天交付留存人工核对。`follow.yml` 验签与发件人（`WHARF_FOLLOW_APP_CLIENT_ID`/`WHARF_FOLLOW_SENDER_ID`/`WHARF_FOLLOW_APP_PRIVATE_KEY`）后按仓串行、创建一次性干净检出与私有 home，仅由已发布 `plumb follow` 拥有 Auto issue/PR/proof/recovery/closure，退出时终止整组进程并清理。
- **Explicit Operator Recovery**：
  - `lib/store/lane/state.py` 的 `recover` 仅对受托操作员开放（不在普通 workflow 或产品输入暴露），须经 `bucket.authorize(receipt)` 在每次写入前复验权威、原写入者停止与当前材料，保留不可变私有日志并升为携带恢复溯源的 v2 当前态，不触碰 provider、不覆写原公开 unknown/intent/custody；状态 CAS 按完整解码文档比对以容忍传输键序差异。
  - Lane 只读 `admission` 内部 Starting 读取允许精确身份的 `queued`；严格准入与内容证明原生运行读取对精确身份 `queued` 最多等待 18 次 10s 只读轮询，仅新鲜 `in_progress` 授权绑定或变更，耗尽即拒绝。
  - 缺失的历史发布保留、损坏或缺失的根 canonical managers、丢失或半成品的语义 `selection` inception、以及队列溢出或取消后的未知远端变更，均拒绝自动续跑或静默修复，必须经显式人工核验恢复。

## Non-goals

- 不替代 Plumb 成为源码声明形状门禁（如 deb systemd unit 形态或开发期仓库治理）或取代 Seatrial 裁决 Scene 测试语义。
- 不部署线上服务、不维护 apt 仓库、不向宿主机或路由器推送配置或启用服务流量（仅发布不可变放置物与只读 feed）。
- 不以只读预检、候选检查、观测型 `promotion-prepare`、语义元数据留存或本地进程隔离冒充激活态 Windtun 晋升门禁、跨对象/跨注册表原子事务、或完整 OS/容器安全沙箱。
- 不对未知写入结果、丢失回执、队列溢出或超时执行自动重试、租约接管、静默回滚或历史证据回填。
- 不为业务产品保留长期本地状态、构建缓存或非登记 shell 胶水；所有分发仅由显式受控调度驱动。

## Authorities

- **组织治理**：[PerishLab delivery governance](https://github.com/PerishLab/.github/blob/main/GOVERNANCE.md)（本文件为 Wharf 仓库级唯一非结构化章程）。
- **仓库结构面**：

| Path | Holds |
| --- | --- |
| `.github/workflows/` | 编排层：单分发路径一文件（`ship.yml`、`depot.yml`、`follow.yml`、`lane.yml`、`manager.yml` 及内部可复用 `intake.yml`/`observe.yml`/`deploy.yml`/`dispose.yml`/`evidence.yml`） |
| `.github/actions/` | 复合动作，一目录一动作（`prepare`、`product`、`preview-admission` 等） |
| `lib/` | 原子共享逻辑，一模块一职责（`content/`、`check/`、`identity/`、`media/`、`package/`、`process/`、`store/`、`parameters.py`） |
| `scripts/` | 薄入口，自仓根以 `python3 -B -m scripts.<name>` 执行 |
| `tests/` | 镜像 `lib/` 与 `scripts/` 的测试，及 `tests/cfworker/` 原生协议测试 |
| `resources/` | 非代码声明与基准（仅经 `lib/content/resources.py` 读取：`units.json`、`parameters.json`、`actions.json`、`releases.json`、`registries.json`、`build/config.json`、`check/*`、`identity/*`、`manager/`） |
| `.githooks/pre-commit` | 唯一本地门禁 |

- **外部与原生记录面**：
  - GitHub Actions 原生运行/作业/步骤与 `WHARF_APP_*`、`WHARF_FOLLOW_*`、`WHARF_LANE_*` 受托配置；
  - R2 私有存储（`workload/<ver>/<key>/`、`plan/...`、`verified/...`、`perish-wharf-yard`、`lane/v1/...`）与公开权威（`v1/releases/<channel>/<marker>/{seal,distribution}.json`、`v1/channels/<channel>.json`、`v1/objects/sha256/...`、`v1/apk/channels/...`、`https://cargo.perish.uk/`、Depot `channels/<channel>/scenes/latest.json`、`lane/v1/evidence/<digest>.json`）。

### 本地 Simplex 引理包核验

首次 RC 前可在 Wharf 根目录独立检查同一目录里的 `source.tar` 与 `seal.toml`。把 `PARCEL` 指向本地组包所得的坐标目录，显式传入预期坐标。例如，在隔离 Simplex 工作区中用 `simplex publish lemmas/keel --home "$STORE"` 生成本地文件后，回到 Wharf 根目录执行以下命令。

```sh
PARCEL="$STORE/store/perish/keel/0.34.0/stable"
python3 -B -m scripts.selfcheck simplex-parcel --reference perish/keel/0.34.0/stable --source "$PARCEL"
```

此入口与发行流程共用引理印章解析、坐标核对及源码归档摘要检查。它只读本地文件，无需发布凭据，不访问注册表，不生成标记。标准输出为 `wharf.simplex-parcel/v1` JSON，退出 0 且 `ok=true` 表示通过。拒绝时退出 2，`stage` 和 `detail` 指出失败位置与原因。`source`、`seal` 是实际读取的两份文件的 SHA-256，未读取的文件不提供摘要。`tool` 是核验模块和参数解析模块导入闭包及相关资源的摘要。结果不授予发布或晋级资格。无参数的仓库自检仍按原约定执行。

## Verification

本地唯一门禁为 `.githooks/pre-commit`（通过 `git config core.hooksPath .githooks` 启用），提交前须确定性通过：

```sh
python3 -B -m scripts.selfcheck
python3 -B -m unittest discover -s tests -t . -q
```

- `scripts.selfcheck` 校验目录结构、顶层与非结构化文件白名单、代码体量与嵌套上限、导入边界、词汇表、Action SHA/运行时与登记命令、以及 `resources/check/windtun.json` 与 `resources/check/semantics.json` 规范向量。
- 涉及安装管理器、Windows 进程边界、Plumb 源码租约测试或指定 RC 库包时，通过 `.github/workflows/manager.yml` 在原生 `windows-2025` / macOS runner 上完成端到端演练。

## Exit

- **Split**：当某条非发布路径（如 Static Lane 预览控制面、Depot 寄存或 Follow 调度）具备独立凭据域、独立生命周期且不再共享 `lib/store` 与 `lib/identity` 契约时，可拆分为独立仓库并保留显式公开契约边界。
- **Handoff**：当 Windtun 晋升门禁或版本语义校验在真实 canary 验证后转为激活态时，须通过显式变更更新受保护 `main` 上的 `resources/check/windtun.json` / `resources/check/semantics.json` 与本宪章对应条款，禁止隐式启用。
- **Retire**：仅当组织级分发枢纽被新一代完全替代且所有受管产品的 `v1/channels/`、Depot 指针、`perish-cargo` 稀疏索引及公开证明读回完成迁移或归档后，方可退役本仓库。
