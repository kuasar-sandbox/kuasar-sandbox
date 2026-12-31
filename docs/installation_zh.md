[English](installation.md) | [简体中文](installation_zh.md)

# 安装与版本选择

选择一个已发布的聚合版本，再获取当前任务需要的输入。聚合固定六个发布单元，Runtime 与 VMLinux 的组件 tag 独立。不要混搭组件 Latest，也不要用 `main` 文件替换旧包中的工具。保存聚合 tag，并按该版本附带的指南使用其实际能力。

## 选择安装路径

| 任务 | 输入 | 下一步 |
| --- | --- | --- |
| 首次本地 Guest 命令 | 已发布的 node-infra 镜像和空的私有卷 | [快速开始](quickstart_zh.md) |
| 具有站点配置的持久节点 | 同版本 node-infra 镜像与 `node-infra-deploy-<version>.tar.gz` | [node-infra 部署](node-infra_zh.md) |
| Registry/Router、独立 Store/Cache 或原生组件 | 所选原生组件归档与 platform 指南 | 下方原生安装流程，再按[部署指南](deployment_zh.md)配置 |
| 开发、Demo 或完整发布验证 | 原生产品/platform，加匹配的 Workbench 镜像 | 下方显式设 `DOWNLOAD_WORKBENCH=1`，再按[发布验证](../test/QUICKSTART_zh.md)操作 |

首次使用从[快速开始](quickstart_zh.md)的 **`docker pull` + `docker run`** 进入。
镜像包含配套的节点服务及 Guest 启动输入；宿主工具和独立原生组件包用于下方其他安装路径。

## 节点镜像与部署包

在线首次运行按[快速开始](quickstart_zh.md)选择镜像。GHCR 引用是 `ghcr.io/kuasar-sandbox/node-infra:<aggregate-tag>`，**保留 `release-` 前缀**。记录实际解析出的平台 manifest/镜像身份。Docker 或 Podman 提供容器运行环境，镜像提供产品二进制、systemd 和启动输入。

部署配置化服务时，从该精确聚合版本的 GitHub Release 下载 `node-infra-deploy-<aggregate-tag>.tar.gz`。按 Release API 中资产的原生 size 和 `sha256:` digest 校验，再解压到新目录。包中包含 `bin/node-infra-ctl`、`templates/`、`examples/`、`release.json` 和双语 `README` 指南。`release.json` 绑定平台 manifest、镜像配置与离线归档；这些不同摘要标识不同对象。

离线 Docker 使用 `node-infra-<tag>-linux-<amd64|arm64>.docker.tar.gz`，Podman 也支持对应 `.oci.tar.gz`。在 `docker load` 或 `podman load` 前校验所选资产大小和摘要。使用导入后的镜像身份，在服务启动时禁用隐式拉取。运行节点镜像不以源码包、Workbench 镜像或独立原生组件包为前提。详见[发布输入与主机要求](node-infra_zh.md#前置条件与发布输入)。

### 可选的后续下载与离线归档获取

`node-infra-ctl download` 获取其他版本的部署包及可选镜像归档。在已解压的部署包内，
通过 Python 3.9+ 运行 `./bin/node-infra-ctl`。下载命令不需要 root、Docker、Podman、
GitHub 登录或编译器；源码工作区入口是 `python3 node-infra/deploy/bin/node-infra-ctl`。

```sh
: "${RELEASE_VERSION:?Set the exact aggregate tag to download}"
./bin/node-infra-ctl download \
  --release "$RELEASE_VERSION" --output "$PWD/node-download" --json
# 离线 Docker：使用新目录，并添加 --image-format docker。
# 离线 Podman：添加 --image-format oci；--arch 接受 amd64 或 arm64。
```

默认只下载匹配部署包；在线用户按输出中的精确 GHCR 引用拉取镜像。显式指定镜像格式时，只增加所选架构的镜像归档。工具固定 GitHub asset ID，流式校验发布大小与 SHA-256，全部所选文件通过后才写 `download.json`。它不导入镜像，也不安装或启动服务。已有输出目录会被拒绝。下载失败时保留此前已验证文件供检查，删除部分下载文件，不生成成功记录；重试使用新目录。下方完整原生组件安装器继续用于独立运行的角色。

## 原生组件与可选 Workbench

在原生 Linux 的同一 Bash 会话中依次执行下方三个命令块，需要 Python 3.9+、curl、GNU tar 和 sha256sum。只有可选的 Workbench 导入需要 Docker，不需要 GitHub 登录、源码检出或编译器。运行时主机条件仍以所选组件部署指南为准。将 `RELEASE_VERSION` 设为显式聚合 tag，留空则只解析一次 Stable。需要 Demo/开发/验证时，在第一块命令前显式设置 `DOWNLOAD_WORKBENCH=1`；默认只下载原生产品和指南。

### 原生 Linux x86_64 可选安装 Sentry

仅在聚合清单已选定 Sentry 版本时，于第一个命令块前设置 `DOWNLOAD_SENTRY=1`。
安装器从 guest-runtime 额外下载一个归档，核对清单固定的 SHA-256、三个文件及 Runtime 能力，
再执行 `sandbox-ctl gvisor --check`。全部通过后才移入新目录。父目录须允许 Sentry 的运行身份
逐级访问。KVM 无需安装此扩展。该扩展仅适用于 x86_64 原生部署，独立于 node-infra 镜像。

每次升级都使用新目录。只要内存快照还引用旧构建，就保留对应的完整安装目录和下载文件。
验证失败时继续使用原目录。回退时将整个运行路径切回旧目录，重新设置 `RELEASE`，
执行 `"$RELEASE/bin/sandbox-ctl" gvisor --check` 后再重试恢复。禁止单独替换助手或 Runtime Bundle。

## 选版并下载本机架构的输入

先检查 Release 的完整资产集合，再只下载本机架构及共享 platform 包。Workbench 为可选项，按验证指南操作时设 `DOWNLOAD_WORKBENCH=1`。下载固定 GitHub 资产 ID，并校验 GitHub 原生大小和 SHA-256 digest；摘要缺失或校验失败立即停止。历史正文机器块和 SHA256SUMS 均被忽略。

`node-infra-v2` 的完整集合包含 20 项资产，新增从相同 node-infra 镜像转换的两种
架构 Docker 归档。历史 `node-infra-v1` 保持 18 项资产契约，其中包括两种原生架构的 node-infra OCI
归档和共享部署包。本安装流程下载适用于本机架构的 7 项资产；设置
`DOWNLOAD_WORKBENCH=1` 时下载 8 项。node-infra 的独立 OCI 归档与部署包，按所选版本
platform 包内的 `guide/node-infra_zh.md` 指南下载和使用。

`files.tsv` 仅在本地保存已下载文件的名称、大小和哈希，供离线复核；它不是发布资产或测试记录。每次使用新的下载和安装目录。

内联 Python 校验使用 `-I` 隔离模式，防止继承的 `PYTHONOPTIMIZE` 关闭断言校验。

```bash
set -euo pipefail
RELEASE_VERSION="${RELEASE_VERSION:-}"
ARCH="$(uname -m)"
case "$ARCH" in x86_64|aarch64) ;; *) echo "unsupported native architecture: $ARCH" >&2; exit 1 ;; esac
DOWNLOAD_WORKBENCH="${DOWNLOAD_WORKBENCH:-0}"
DOWNLOAD_SENTRY="${DOWNLOAD_SENTRY:-0}"
export ARCH DOWNLOAD_WORKBENCH DOWNLOAD_SENTRY
ASSETS_TSV="$(mktemp)"
trap 'rm -f -- "$ASSETS_TSV"' EXIT
RELEASE_VERSION="$(python3 -I - "$RELEASE_VERSION" "$ASSETS_TSV" <<'PY'
import base64, json, os, re, sys
from urllib.request import Request, urlopen
requested, output = sys.argv[1:]
api = 'https://api.github.com/repos/kuasar-sandbox/kuasar-sandbox'
version_re = r'(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:-preview\.[0-9]{8}(?:\.[1-9][0-9]*)?)?'
assert not requested or re.fullmatch('release-v' + version_re, requested), 'invalid aggregate version'
def read(path, repository=api):
    request = Request(repository + path, headers={'Accept': 'application/vnd.github+json',
                                          'X-GitHub-Api-Version': '2022-11-28'})
    with urlopen(request, timeout=60) as response:
        return json.load(response)
release = read('/releases/tags/' + requested if requested else '/releases/latest')
tag = release['tag_name']
assert re.fullmatch('release-v' + version_re, tag) and (not requested or tag == requested)
assert release['draft'] is False and release['prerelease'] == ('-preview.' in tag)
# The tag fixes the manifest. Never reinterpret an old version using main/latest.
commit = read('/commits/refs/tags/' + tag)['sha']
path = 'releases/' + ('daily-preview.yaml' if '-preview.' in tag else 'release.yaml')
response = read('/contents/' + path + '?ref=' + tag)
assert response['type'] == 'file' and response['encoding'] == 'base64'
text = base64.b64decode(response['content']).decode('utf-8')
assert read('/commits/refs/tags/' + tag)['sha'] == commit, 'tag moved during manifest download'
fields, units, section = {}, {}, ''
for raw in text.splitlines():
    line = raw.split('#', 1)[0].rstrip()
    if not line.strip():
        continue
    if not raw[:1].isspace():
        key, separator, value = line.partition(':')
        assert separator, 'invalid manifest'
        section = key
        if key in ('version', 'preview_version', 'delivery', 'sentry_tag', 'sentry_sha256'):
            assert key not in fields, 'duplicate manifest field'
            fields[key] = value.strip()
    elif section == 'components':
        match = re.fullmatch(r'  ([a-z]+): +([^ ]+)', line)
        assert match, 'invalid component selection'
        unit, version = match.groups()
        assert unit not in units, 'duplicate selected component'
        units[unit] = version
assert set(units) == {'accelerator', 'connector', 'sandboxer', 'orchestrator', 'runtime', 'vmlinux'}
assert fields['version'] + ('-' + fields['preview_version'] if '-preview.' in tag else '') == tag
for unit, version in units.items():
    prefix = unit + '-v' if unit in ('runtime', 'vmlinux') else 'v'
    assert re.fullmatch(prefix + version_re, version), ('invalid component tag', unit)
    assert '-preview.' in tag or '-preview.' not in version, ('Stable requires stable component', unit)
contract = fields.get('delivery', 'historical')
modern = contract in ('workbench-v1', 'node-infra-v1', 'node-infra-v2')
assert contract == 'historical' or modern
assert 'delivery' not in fields or modern, 'unsupported explicit delivery contract'
arch = os.environ['ARCH']
workbench = os.environ['DOWNLOAD_WORKBENCH']
assert workbench in ('0', '1')
assert workbench == '0' or modern, 'selected version has no Workbench; use its native guide with DOWNLOAD_WORKBENCH=0'
def names(architecture):
    result = set()
    for unit, version in units.items():
        if unit == 'runtime':
            result.add(f'sandbox-runtime-{architecture}-{version.removeprefix("runtime-")}.tar.gz')
        elif unit == 'vmlinux':
            result.add(f'vmlinux-{architecture}-{version.removeprefix("vmlinux-")}.tar.gz')
        else:
            result.add(f'{unit}-{version}-linux-{architecture}.tar.gz')
    return result
assets = [a for a in release['assets'] if a['name'] != 'SHA256SUMS']
actual = {a['name'] for a in assets}
assert len(actual) == len(assets), 'duplicate asset name'
platform_name = f'platform-{tag}.tar.gz'
expected = {platform_name} | names('x86_64')
if modern or actual & names('aarch64'):
    expected |= names('aarch64')
if modern:
    expected |= {f'workbench-{a}-{tag.removeprefix("release-")}.tar.gz' for a in ('x86_64', 'aarch64')}
if contract in ('node-infra-v1', 'node-infra-v2'):
    expected |= {f'node-infra-{tag}-linux-{a}.oci.tar.gz' for a in ('amd64', 'arm64')}
    expected.add(f'node-infra-deploy-{tag}.tar.gz')
    if contract == 'node-infra-v2':
        expected |= {f'node-infra-{tag}-linux-{a}.docker.tar.gz' for a in ('amd64', 'arm64')}
assert actual == expected, 'missing or unexpected aggregate asset'
# Node-infra inputs use their separate guide, outside this native extraction set.
selected = {platform_name} | names(arch)
if workbench == '1':
    selected.add(f'workbench-{arch}-{tag.removeprefix("release-")}.tar.gz')
assert selected <= actual, 'selected native architecture is unavailable'
sentry = os.environ.get('DOWNLOAD_SENTRY', '0')
assert sentry in ('0', '1')
guest = 'https://api.github.com/repos/kuasar-sandbox/guest-runtime'
if sentry == '1':
    pin, sha = fields.get('sentry_tag', ''), fields.get('sentry_sha256', '')
    assert arch == 'x86_64' and modern, 'native Linux x86_64 required for Sentry'
    assert re.fullmatch('sentry-v' + version_re, pin) and '-preview.' not in pin
    assert re.fullmatch('[0-9a-f]{64}', sha), 'selected aggregate has no pinned Sentry'
    extension = read('/releases/tags/' + pin, guest)
    assert extension['tag_name'] == pin and extension['draft'] is False and extension['prerelease'] is False
    name = 'gvisor-sentry-x86_64-' + pin.removeprefix('sentry-') + '.tar.gz'
    item, = [asset for asset in extension['assets'] if asset['name'] == name]
    assert item['digest'] == 'sha256:' + sha, 'Sentry archive differs from aggregate pin'
    assets.append(item)
    selected.add(name)
with open(output, 'w', encoding='utf-8') as stream:
    for asset in sorted(assets, key=lambda a: a['name']):
        name, size, digest, aid = (asset.get(k) for k in ('name', 'size', 'digest', 'id'))
        assert re.fullmatch(r'[A-Za-z0-9._-]+', name)
        assert asset['state'] == 'uploaded' and type(aid) is int and aid > 0
        assert type(size) is int and size > 0
        assert re.fullmatch(r'sha256:[0-9a-f]{64}', digest or ''), ('missing asset digest', name)
        if name in selected:
            repository = guest if name.startswith('gvisor-sentry-') else api
            stream.write(f'{name}\t{size}\t{digest}\t{repository}/releases/assets/{aid}\n')
print(tag)
PY
)"
DOWNLOAD_DIR="$PWD/kuasar-download-$RELEASE_VERSION"
INSTALL_DIR="$PWD/kuasar-$RELEASE_VERSION"
test ! -e "$DOWNLOAD_DIR"
test ! -e "$INSTALL_DIR"
mkdir -m 0755 "$DOWNLOAD_DIR"
while IFS=$'\t' read -r name size digest url; do
    curl --fail --silent --show-error --location --retry 4 \
        -H 'Accept: application/octet-stream' -H 'X-GitHub-Api-Version: 2022-11-28' \
        --output "$DOWNLOAD_DIR/$name.part" "$url"
    test "$(stat -c %s "$DOWNLOAD_DIR/$name.part")" = "$size"
    test "sha256:$(sha256sum "$DOWNLOAD_DIR/$name.part" | awk '{print $1}')" = "$digest"
    mv "$DOWNLOAD_DIR/$name.part" "$DOWNLOAD_DIR/$name"
done <"$ASSETS_TSV"
cut -f1-3 "$ASSETS_TSV" >"$DOWNLOAD_DIR/files.tsv"
rm -f -- "$ASSETS_TSV"
trap - EXIT
printf 'Selected aggregate Release: %s\n' "$RELEASE_VERSION"
```

## 复核所选字节并解压产品与材料

复核每个已下载文件，再检查归档类型、路径、权限及跨包路径冲突，全部通过后才解压。未选择架构的文件无需下载。Workbench 单独导入。

```bash
set -euo pipefail
python3 -I - "$DOWNLOAD_DIR" <<'PY'
import hashlib, pathlib, re, sys, tarfile
root = pathlib.Path(sys.argv[1])
rows = [line.split('\t') for line in (root / 'files.tsv').read_text().splitlines()]
assert rows and all(len(row) == 3 for row in rows), 'invalid local file list'
assert len(rows) == len({row[0] for row in rows}), 'duplicate local filename'
archives = []
for name, size, digest in rows:
    assert re.fullmatch(r'[A-Za-z0-9._-]+\.tar\.gz', name), 'unsafe filename'
    assert size.isdecimal() and int(size) > 0 and re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
    asset = root / name
    assert asset.is_file() and not asset.is_symlink(), ('missing selected asset', name)
    assert asset.stat().st_size == int(size), ('selected asset size', name)
    hasher = hashlib.sha256()
    with asset.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            hasher.update(chunk)
    assert 'sha256:' + hasher.hexdigest() == digest, ('selected asset digest', name)
    if not name.startswith('workbench-'):
        archives.append(name)
types = {}
for archive in archives:
    with tarfile.open(root / archive, "r:gz") as stream:
        for member in stream.getmembers():
            raw = member.name
            assert raw and not raw.startswith("/"), (archive, raw)
            while raw.startswith("./"):
                raw = raw[2:]
            raw = raw.rstrip("/")
            if raw in ("", "."):
                assert member.isdir(), (archive, member.name)
                assert not (member.mode & 0o6000), (archive, member.name, oct(member.mode))
                continue
            assert "\\" not in raw and not any(ord(c) < 32 for c in raw), (archive, raw)
            path = pathlib.PurePosixPath(raw)
            assert not path.is_absolute() and ".." not in path.parts and "." not in path.parts
            assert "/".join(path.parts) == raw, (archive, raw)
            kind = "dir" if member.isdir() else "file" if member.isfile() else "unsupported"
            assert kind != "unsupported", (archive, raw, member.type)
            assert not (member.mode & 0o6000), (archive, raw, oct(member.mode))
            assert kind == "dir" or not (member.mode & 0o002), (archive, raw, oct(member.mode))
            prior = types.get(raw)
            assert prior is None or prior == kind == "dir", (archive, raw, prior, kind)
            for parent in path.parents:
                if str(parent) != ".":
                    assert types.get(str(parent)) != "file", (archive, raw, str(parent))
            if kind == "file":
                assert not any(existing.startswith(raw + "/") for existing in types), (archive, raw)
            types[raw] = kind
PY
INSTALL_PARENT="$(dirname "$INSTALL_DIR")"
STAGE_DIR="$(mktemp -d "$INSTALL_PARENT/.kuasar-install.XXXXXX")"
cleanup_stage() {
    case "$STAGE_DIR" in "$INSTALL_PARENT"/.kuasar-install.*) rm -rf -- "$STAGE_DIR" ;; esac
}
trap cleanup_stage EXIT
while IFS=$'\t' read -r name size digest; do
    case "$name" in workbench-*) continue ;; esac
    tar --extract --gzip --no-same-owner --no-same-permissions \
        --file "$DOWNLOAD_DIR/$name" --directory "$STAGE_DIR"
done <"$DOWNLOAD_DIR/files.tsv"
test -f "$STAGE_DIR/test/demo/demo_common.sh"
test -f "$STAGE_DIR/test/demo/requirements.txt"
test -f "$STAGE_DIR/bin/sandbox-init"
test -x "$STAGE_DIR/bin/sandbox-init"
test -d "$STAGE_DIR/test"
if [ "$DOWNLOAD_WORKBENCH" = 1 ]; then
    test -f "$STAGE_DIR/workbench/workbench"
    test -d "$STAGE_DIR/guide"
    test -f "$STAGE_DIR/test/demo/prepared.py" || {
        echo 'selected Release predates the prepared Demo guide; use its bundled instructions' >&2
        exit 1
    }
fi
if [ "${DOWNLOAD_SENTRY:-0}" = 1 ]; then
    IFS=$'\t' read -r tag sha <"$STAGE_DIR/guide/sentry.tsv"
    test "sha256:$(sha256sum "$DOWNLOAD_DIR/gvisor-sentry-x86_64-${tag#sentry-}.tar.gz" | awk '{print $1}')" = "sha256:$sha"
    python3 -I "$STAGE_DIR/guide/check-sentry.py" "$tag" --stage "$STAGE_DIR"
    chmod 0755 "$STAGE_DIR"
else
    test ! -e "$STAGE_DIR/bin/gvisor-bin"
fi
mv "$STAGE_DIR" "$INSTALL_DIR"
STAGE_DIR=""
trap - EXIT
```

## 单独导入 Workbench

显式设置 `DOWNLOAD_WORKBENCH=1` 时，导入已下载归档，检查本机架构与版本，
再保留本地 image ID 用于启动。`DOWNLOAD_WORKBENCH=0` 时，下方命令只设置
`RELEASE` 并将 `IMAGE` 留空，不调用 Docker，也不寻找未下载的归档。

```bash
RELEASE="$INSTALL_DIR"
IMAGE=""
if [ "$DOWNLOAD_WORKBENCH" = 1 ]; then
    IMAGE_TAG="ghcr.io/kuasar-sandbox/workbench:${RELEASE_VERSION#release-}"
    docker load --input "$DOWNLOAD_DIR/workbench-$ARCH-${RELEASE_VERSION#release-}.tar.gz"
    case "$ARCH" in x86_64) DOCKER_ARCH=amd64 ;; aarch64) DOCKER_ARCH=arm64 ;; esac
    test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$IMAGE_TAG")" = "linux/$DOCKER_ARCH"
    test "$(docker image inspect --format '{{ index .Config.Labels "org.opencontainers.image.version" }}' "$IMAGE_TAG")" = "$RELEASE_VERSION"
    IMAGE="$(docker image inspect --format '{{.Id}}' "$IMAGE_TAG")"
    printf 'Local Workbench image: %s\n' "$IMAGE"
fi
printf 'Release directory: %s\n' "$RELEASE"
```

根据实际下载的输入选择下一步：

- **Workbench：** 在当前会话保留 `RELEASE`、`IMAGE` 和 `ARCH`，继续
  [发布验证](../test/QUICKSTART_zh.md)。启动器来自
  `$RELEASE/workbench/workbench`。复用已验证安装时，使用其发布目录和本地 image ID。
- **仅原生产品：** 使用 `RELEASE` 和 `ARCH`，按该版本包内的部署或原生指南继续。
  此时没有可启动的 Workbench 镜像，不要执行 Workbench 启动命令。

缺文件、架构不符、摘要、权限或路径检查失败时停止，不要从其他版本获取替代文件。

## 安装结果

保留所选聚合 Tag、`files.tsv` 和原始下载包。`bin/` 保存产品工具，`guide/README.md` 是项目入口，`guide/index.md` 是完整文档目录，组件指南在 `guide/<component>/`。测试与演示材料在 `test/`，Workbench 在独立镜像中。历史版本的目录以其自带指南为准。
