[English](installation.md) | [简体中文](installation_zh.md)

# Installation and version selection

Choose one published aggregate and the inputs for the task you will run. The
aggregate fixes six release units; Runtime and VMLinux have independent component
tags. Do not combine component Latest releases or replace an old package's tools
with files from `main`. Record the selected aggregate tag and use its packaged
guides for that version's capabilities.

## Choose the installation path

| Task | Inputs | Continue with |
| --- | --- | --- |
| First local Guest command | Published node-infra image and an empty private volume | [Quick Start](quickstart.md) |
| Persistent node with site configuration | Same-version node-infra image and `node-infra-deploy-<version>.tar.gz` | [node-infra deployment](node-infra.md) |
| Registry/Router, separately operated Store/Cache or native components | Selected native component archives and platform guides | Native installation below, then [deployment](deployment.md) |
| Development, Demo or full release validation | Native products/platform plus the matching Workbench image | Set `DOWNLOAD_WORKBENCH=1` below, then [release validation](../test/QUICKSTART.md) |

For first use, start with **`docker pull` + `docker run`** in
[Quick Start](quickstart.md). The image contains the coordinated node services and
Guest boot inputs. Host tools and native component archives serve the other
installation paths below.

## Node image and deployment package

For an online first run, use the image-selection commands in [Quick Start](quickstart.md).
The GHCR reference is `ghcr.io/kuasar-sandbox/node-infra:<aggregate-tag>`;
**retain the `release-` prefix**. Record the resolved platform manifest/image
identity. Docker or Podman supplies the container runtime, while the image
supplies product binaries, systemd and boot inputs.

For a configured service, download `node-infra-deploy-<aggregate-tag>.tar.gz`
from that exact aggregate's GitHub Release. Verify the asset's native size and
`sha256:` digest from the Release API, then extract to a new directory. It contains
`bin/node-infra-ctl`, `templates/`, `examples/`, `release.json` and bilingual
`README` guides. `release.json` binds the platform manifest, image configuration
and offline archives; their different digests refer to different objects.

Offline Docker uses `node-infra-<tag>-linux-<amd64|arm64>.docker.tar.gz`;
Podman also supports the corresponding `.oci.tar.gz`. Verify the selected asset
size/digest before `docker load` or `podman load`. Use the loaded image identity
and disable implicit pulls at service startup. The source package, Workbench
image and separate native component archives are not prerequisites for running
the node image. See [release inputs and host requirements](node-infra.md#prerequisites-and-release-inputs).

### Optional repeat and offline downloads

`node-infra-ctl download` retrieves another deployment package and optional image
archive. From an extracted deployment package, run `./bin/node-infra-ctl` with
Python 3.9+. The download command does not require root, Docker, Podman, GitHub
login or a compiler. The source-workspace entry is
`python3 node-infra/deploy/bin/node-infra-ctl`.

```sh
: "${RELEASE_VERSION:?Set the exact aggregate tag to download}"
./bin/node-infra-ctl download \
  --release "$RELEASE_VERSION" --output "$PWD/node-download" --json
# For offline Docker, use a new directory and add --image-format docker.
# For offline Podman, add --image-format oci; --arch accepts amd64 or arm64.
```

The default downloads only the matching deployment package; online users pull
the image from the printed exact GHCR reference. An explicit image format adds
only the selected architecture's archive. The tool fixes each GitHub asset ID,
checks its published size and SHA-256 while streaming, and writes `download.json`
only after all requested files pass. It neither imports images nor installs or
starts services. Existing output directories are refused. If a download fails,
verified earlier files remain for inspection, partial files are removed and no
success receipt is written; retry in a new directory. The complete native
component installer below remains available for separately operated roles.

## Native components and optional Workbench

Run the following three command blocks in one Bash shell on native Linux with
Python 3.9+, curl, GNU tar and sha256sum. Docker is required only for the optional
Workbench import. No GitHub login, source checkout or compiler is needed.
Runtime host requirements remain in the selected component's deployment guide.
Set `RELEASE_VERSION` to an explicit aggregate tag; leaving it empty resolves
Stable once. Set `DOWNLOAD_WORKBENCH=1` before the first block only when you need
Demo/development/validation. The default downloads native products and guides.

### Optional Sentry on native Linux x86_64

Set `DOWNLOAD_SENTRY=1` before the first block only for an aggregate that pins a
Sentry release. This downloads one additional archive from guest-runtime. The
installer checks the selected SHA-256, all three files, Runtime capability and
`sandbox-ctl gvisor --check` before activating the new directory. Choose a path
whose parents are traversable by the Sentry identity. KVM needs no extension.
The extension is unavailable on aarch64 and is separate from node-infra.

Use a fresh prefix for each upgrade. Keep the original directory and downloads
for any memory snapshots that still reference that build. If validation fails,
continue using the old directory. To roll back, switch the whole prefix back,
run `"$RELEASE/bin/sandbox-ctl" gvisor --check` there and retry with that build.
Never replace helpers or the Runtime Bundle individually.

## Select and download native inputs

The complete Release asset set is checked, then only the host architecture and shared platform package are downloaded. Workbench is optional; use `DOWNLOAD_WORKBENCH=1` when following the validation guide. Downloads use fixed GitHub asset IDs and verify GitHub's native size and SHA-256 digest. Missing digests or failed checks stop the download. Historical body markers and SHA256SUMS are ignored.

For `node-infra-v2`, the complete set contains 20 assets, including two Docker
archives from the same node-infra images. Historical `node-infra-v1` keeps its
18-asset contract, including both native
node-infra OCI archives and the shared deployment package. This installation
downloads seven assets for the host architecture, or eight with
`DOWNLOAD_WORKBENCH=1`. Download and use the separate node-infra OCI archives and
deployment package according to `guide/node-infra.md` inside the selected
version's platform package.

`files.tsv` is a local list of downloaded filenames, sizes and hashes for offline rechecking. It is not a published asset or a test record. Use fresh download and installation directories.

The inline Python checks use isolated mode (`-I`) so inherited `PYTHONOPTIMIZE` cannot disable their assertions.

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

## Verify selected bytes and extract products/materials

Recheck every downloaded file, then validate archive types, paths, permissions and cross-archive collisions before extraction. Missing files for an unselected architecture are harmless. Workbench is imported separately.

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

## Import Workbench separately

With explicit `DOWNLOAD_WORKBENCH=1`, import the downloaded archive, check its
native architecture and version, and retain its local image ID for startup. With
`DOWNLOAD_WORKBENCH=0`, this block sets `RELEASE` and leaves `IMAGE` empty without
invoking Docker or looking for an archive that was not downloaded.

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

Choose the next step that matches the downloaded inputs:

- **Workbench:** keep `RELEASE`, `IMAGE` and `ARCH` in this shell and continue with
  [Release validation](../test/QUICKSTART.md). The launcher
  comes from `$RELEASE/workbench/workbench`. For an existing verified installation,
  use its release directory and local image ID.
- **Native products only:** use `RELEASE` and `ARCH` with that version's bundled
  deployment or native guide. There is no Workbench image to start; do not continue
  with Workbench startup commands.

Stop on missing files, wrong architecture, digest, permission or path errors;
do not fetch replacements from another version.

## Installation result

Retain the selected aggregate tag, `files.tsv` and original downloads. Product tools are in `bin/`; `guide/README.md` is the project entry and `guide/index.md` is the complete documentation index, with component guides under `guide/<component>/`. Tests and Demo material are under `test/`; Workbench is a separate image. Historical releases retain the layout documented by their bundled guides.
