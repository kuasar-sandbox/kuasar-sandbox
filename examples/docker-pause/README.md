# What survives a pause?

If an agent can restart its tools and reopen the project, a disk-only pause
may be enough. If it needs the same running process after approval, save
memory too. This experiment checks the difference without Workbench, an
SDK, a model key or a repository checkout.

## Run on an isolated ARM64 test host

Use native Linux ARM64 with KVM, a local rootful Docker Engine, Python 3.9+
and the [quickstart host prerequisites](../../docs/quickstart.md).
Allow 4 CPUs and 6 GiB for a **privileged** disposable node. The script
publishes no ports and uses Docker's `--network=none`. Use a dedicated test
machine, not a shared production host.

1. Download `node-infra-release-v0.4.0-linux-arm64.docker.tar.gz` from
   [v0.4.0 Stable](https://github.com/kuasar-sandbox/kuasar-sandbox/releases/tag/release-v0.4.0).
   Use the Docker archive, not the OCI archive.
2. Save and review [pause.py](pause.py) in the same directory.
3. Run the following in Bash. Loading the archive sets a local tag; the
   commands stop if the tag already exists. If you already loaded this
   exact image, skip straight to the Python command. The script checks
   the image ID and never pulls an image.

```bash
(
  set -e
  archive=node-infra-release-v0.4.0-linux-arm64.docker.tar.gz
  echo "3a9e57e924cd71bc5bf9b06695f2619091dcdc7f49ccf05ce728731edbd6e7c9  $archive" | sha256sum -c -
  existing=$(docker image ls -q localhost/node-infra:release-v0.4.0)
  test -z "$existing" || { echo "Image tag already in use"; exit 1; }
  docker load -i "$archive"
  python3 -I -u pause.py
)
```

## Read the result

```text
Mode            File   Original process
Disk only       kept   gone
Memory + disk   kept   kept
```

Each row uses a fresh sandbox. The script writes a random file marker and
starts a sleeping process with a different random value in its environment.
It waits for the paused state, then reconnects to that sandbox ID.
Both files survive in their respective sandboxes. Disk-only recovery
changes the Guest boot ID and loses the old process marker. With memory,
the boot ID, PID, process start time and process marker must all match.
A reused PID alone would not pass.

Each row prints only after deletion returns success and the same ID returns
HTTP 404. The script stops and removes its container and anonymous volume on
exit, leaving the image loaded. A forced interruption can leave resources
behind. This is a same-node ARM64 check, not a performance test or evidence
of cross-host recovery.
