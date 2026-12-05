# desktop-tools

The Windows programs the desktop app downloads from this Portal, one file per
tool: `<tool>.exe`, or `<tool>.zip` for a tool that is a folder
([Desktop Contract](../docs/DESKTOP_CONTRACT.md), section 6). Only this README
is in the repository; the programs are put here before the image is built:

```bash
scripts/prepare-desktop-tools.sh
docker build -t efp-portal .
```

The Dockerfile copies this directory to `/opt/efp-desktop-tools` and points
`EFP_DESKTOP_TOOLS_DIR` at it. An image built without the script holds no
tool, and its Portal has no desktop side: the pages and the API answer 404.

This is one of two ways. The other needs no new image: a system administrator
pulls the tools, and the app itself, from their GitHub releases on the
Portal's `/desktop/releases` page
([Desktop Contract](../docs/DESKTOP_CONTRACT.md), section 9). A pulled file is
offered instead of the one of the same name here, and what a release does not
hold is still offered from here, so the two can be used together: the image
holds a set that works, and releases move single tools forward.

## A Mac's files

What is in this directory itself is for Windows. A Mac's files are in the
folder `darwin-arm64` inside it: a tool that is one file is `<tool>`, with no
ending, and a tool that is a folder is `<tool>.zip`; the app is
`efp-desktop-darwin-arm64.zip` with `efp-desktop-darwin-arm64.release.json`
([Desktop Contract](../docs/DESKTOP_CONTRACT.md), section 6):

```text
desktop-tools/
  jira.exe  aws.zip  efp-desktop.exe  efp-desktop.release.json
  darwin-arm64/
    jira  aws.zip  efp-desktop-darwin-arm64.zip  efp-desktop-darwin-arm64.release.json
```

The script below makes the Windows files only. A Mac's come from the releases
an administrator pulls, which keep the same layout; or copy them into
`darwin-arm64` before the image is built, and the Dockerfile takes the folder
with the rest.

## What the script puts here

**The connectors' own tools** (`jira`, `confluence`, `jenkins`, `nexus`,
`splunk`, `pgsql`, `heet`, `aws-auth`) are built for Windows from the
`engineering-flow-platform-tools` repository, which the script takes from
`EFP_TOOLS_REPO_DIR`, from a checkout next to this one, or from a fresh clone.
The build machine needs Go, and read access to that repository when it has to
be cloned. Nothing of the build's place or time goes into a program, so a tool
that did not change keeps its hash, and no desktop app downloads it again.

**The other tools** are not built here. Give each as a Windows file; one that
is left out is simply not offered:

| Variable | Tool | What to give |
|---|---|---|
| `DESKTOP_KUBECTL_SOURCE` | `kubectl` | `kubectl.exe` of the release that matches the clusters (within one minor version) |
| `DESKTOP_AWS_CLI_SOURCE` | `aws` | the AWS CLI's folder, the one that holds `aws.exe`, or a zip of it |
| `DESKTOP_ADFS_ASSUME_SOURCE` | `adfs-assume` | `adfs-assume.exe`, when `aws-auth` signs in with the `adfs-assume` provider |
| `DESKTOP_SAML2AWS_SOURCE` | `saml2aws` | `saml2aws.exe`, when `aws-auth` signs in with the `saml2aws` provider |

An `.exe` is offered as `<tool>.exe`. A folder or a `.zip` is offered as
`<tool>.zip` and must hold `<tool>.exe` somewhere in it; packing and checking
one needs Python. The script refuses a file that is not a Windows program,
such as the Linux binary of the same name that the runtime image is built with.

The AWS CLI for Windows comes as an installer. Its folder is what an
administrative install unpacks, for example
`msiexec /a AWSCLIV2.msi /qn TARGETDIR=C:\awscli` on a Windows machine, which
leaves the folder at `C:\awscli\Amazon\AWSCLIV2`.

```bash
EFP_TOOLS_REPO_DIR=../engineering-flow-platform-tools \
DESKTOP_KUBECTL_SOURCE=/downloads/kubectl.exe \
DESKTOP_AWS_CLI_SOURCE=/downloads/AWSCLIV2 \
DESKTOP_SAML2AWS_SOURCE=/downloads/saml2aws.exe \
scripts/prepare-desktop-tools.sh
```

## The app itself

`DESKTOP_APP_SOURCE` names `efp-desktop.exe` as the desktop app's own build
made it. The Portal then offers the app: anyone who can reach the Portal
downloads it from `/desktop/download`, and an installed app finds a newer one
there and updates to it. Next to the program the script expects
`efp-desktop.release.json`, the statement that build signed (the version, the
size, the hash, the signature); `DESKTOP_APP_RELEASE` names it when it is
somewhere else. A statement that does not describe the program stops the run.
The Portal holds no key and checks no signature: the app does, against the
key it was built with ([Desktop Contract](../docs/DESKTOP_CONTRACT.md), section 8).

```bash
DESKTOP_APP_SOURCE=/downloads/efp-desktop.exe scripts/prepare-desktop-tools.sh
```

## Without a new image

`EFP_DESKTOP_TOOLS_DIR` may name any directory the Portal can read, a mounted
volume for example. `scripts/prepare-desktop-tools.sh --out <directory>` fills
it the same way. Each file is put in place whole, and the Portal offers a
replaced tool with its new hash at the next request, without a restart.
