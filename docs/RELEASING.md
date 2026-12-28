# Releasing Wayfinder Aura

Keep merging to `main`. Users choose how new they want Aura to be; releases
follow from that by themselves, unless someone holds a beta back.

## Channels

| Channel | Who | What they get | How often |
|---|---|---|---|
| **Stable** (default) | customers | a beta that held up for 5 days | every 2 weeks at most, when there is something worth shipping |
| **Beta** | testers, friends, anyone who opts in | `main` as of last night | at most once a day, only when `main` changed |

Users pick in **Settings → Updates & Diagnostics → Update channel** (config `update_channel`). An
install that never picked follows its own build: a beta build stays on Beta.
Moving from Beta back to Stable keeps the installed beta until the next stable
release outranks it. The website's download page offers Stable, with a Beta
link (`/aura/download/mac?channel=beta`).

The app checks GitHub once a day (and from the menu bar's *Check for
Updates…*) and offers the newest release on its channel that carries a
download for that platform (`src/wayfinder/core/app_updates.py`).

## What happens by itself

The **Beta** workflow (`.github/workflows/beta.yml`) runs every night at 09:00
UTC, and on demand from Actions → Beta → Run workflow. It cuts
`vX.Y.Z-beta.N` when `main` moved since the last beta and `main`'s required
checks (`Quality`, `Platform smoke (macOS)`, `Windows tests`) passed;
otherwise it does nothing and tries again the next night
(`scripts/release/cut_beta.py`).

- The tag points at a one-commit `release: X.Y.Z-beta.N` on top of `main`
  that stamps the version into every file (`scripts/release/versioning.py`).
  `main` is never written.
- The Release workflow then builds the AppImage, the Flatpak and the Windows
  installer and publishes a GitHub **prerelease**. The Windows installer is
  attached by its own job (`publish-windows`), so Linux never waits on it.
- The Mac DMG is built, notarized and attached by the **Mac release watcher**
  on the Mac Studio (below). It starts as soon as the tag's Release run does,
  so the DMG is usually attached minutes after the release appears.
- A beta is finished when its release carries the AppImage, its zsync file,
  the Flatpak and the Windows installer. If the dispatch, the build or an upload failed, the next
  night waits on that beta's build, or starts it once more while the app on
  `main` is unchanged. Once it has changed (say, with the fix: a tag always rebuilds
  with the workflow it was cut with), the next beta replaces it instead.
  After two builds that left it unfinished it is left for a person
  (Actions → Release). Promotion never picks an unfinished beta.
- Linux releases also carry `SHA256SUMS-linux.txt` (the AppImage and
  Flatpak checksums), from the first beta after 2026-10-05. Completeness does
  not require it, so the betas cut before it stay promotable; check that it is
  there when you QA a release.
- Changes to documents alone (`*.md` except `CHANGELOG.md`, `docs/`, `screenshots/`)
  bring no new beta: the app would be the same. Run Beta by hand with "force" to cut one anyway.
- Automated betas older than 14 days that are not among the newest 5 are
  deleted (release and tag). Stable releases and older hand-made tags are
  never touched.
- The release is announced in Slack like any other.

To pause betas, disable the Beta workflow in Actions (re-enable to resume).

## When nothing ships

A green nightly Beta run does not mean a beta shipped. It only cuts the tag;
the Release workflow builds and publishes it. A failed build can leave the
tag without a release, or a published release missing that platform's assets. From 2026-10-09 to 2026-10-14 every Release run failed while the
nightly runs stayed green ("main is unchanged since v1.2.1-beta.4"), so the
website kept offering v1.2.0 and beta.2. Check the builds, not the cuts:

```bash
gh run list --workflow release.yml --limit 5
gh api repos/wayfindercollective/wayfinder-aura/actions/runners \
  --jq '.runners[] | "\(.name)\t\(.status)"'
```

The website follows the releases by itself (`/aura/download/mac` redirects to
the newest stable DMG, `?channel=beta` to the newest beta), so there is
nothing to update there; a stale download link means the release is missing.

The Mac Studio carries most of the pipeline: the Mac CI queue, the poller that
admits Windows jobs, the Mac release watcher and, while the repository
variable `SLACK_POSTER` is `local`, the Slack posts that announce failed
builds. When it is down or wedged, CI, releases and the failure alerts stop
together. The GitHub-side poster is no fallback yet: on 2026-10-14 the Linux
runner had no `jq`, which `.github/scripts/slack-notify.sh` needs, so its
posts failed with `invalid_payload`.

## Versions

Semantic versioning. `main`'s `pyproject.toml` names the **next stable
release**: today `1.2.0`, so nightly betas are `1.2.0-beta.N`. After `v1.2.0`
ships, betas move to `1.2.1-beta.N` by themselves. Raise `main` to the next
minor (`1.3.0`) in the first pull request that adds a feature; patch releases
are fixes only.

## CHANGELOG

Every user-visible pull request adds one bullet under `## [Unreleased]` in
`CHANGELOG.md`, starting with a bold sentence:

```markdown
- **Aura uses about a sixth of the CPU while it waits.** Details…
```

The bold leads become the AppStream release notes (Flatpak, software
centres) and the list shown with each beta, so write them for users.

## Promoting a beta to Stable

The **Stable** workflow (`.github/workflows/stable.yml`) does this once a day
(GitHub often starts it hours late), so a good beta never waits for someone to remember it
(v1.3.2-beta.14 was ready on 2026-12-17 and stayed on Beta). It takes the
newest beta that has been complete for 5 days and promotes it, unless:

- **an issue labelled `blocks-stable` stands against it.** Open one for any bug
  Stable users must not get. While it is open it holds every beta, and a Stable
  release that is not finished yet stays unfinished. Closed as fixed, it still holds the betas that lack the fix: write "Fixed in
  v1.3.2-beta.15" in its text, or the betas cut before it was closed count.
  Close it as "not planned" when it was a false alarm.
- the last Stable release is less than 14 days old;
- the beta changes nothing a user would notice (no notes in the CHANGELOG).

The run's summary in Actions → Stable says which. When it promotes, it pushes
the notes branch and opens an issue that links to its pull request form, which
the workflow's token may not submit. Until that is merged, the next releases
leave out the notes Stable users already had. If the Release build of a stable tag failed, the next run
starts it once more, then turns red until someone looks, as it does when any
platform's download is missing. GitHub may refuse the tag when a workflow file
changed after the beta was cut; the run then turns red and names the command to
run by hand. To pause it, disable the Stable workflow in Actions.

To ship sooner, or by hand:

When to ship: the beta is **complete** (AppImage, zsync, Flatpak, the
Windows installer and the signed Mac DMG all attached) and has been for at least **5 days**, nobody has
reported a blocker against it (feedback, crash reports), and
`## [Unreleased]` has something a user would notice. Otherwise wait for the
next beta. The script never promotes an incomplete beta; the soak counts from
its last required download.

```bash
GH_TOKEN=$(gh auth token --user wayfindercollective) \
  python scripts/release/promote.py            # newest beta, version X.Y.Z
# or: --beta v1.2.0-beta.4 --version 1.2.0     # --dry-run to preview
```

It ships **exactly the code the beta was built from**, not today's `main`:

1. commits `release: X.Y.Z` on the beta's `main` commit, moving that beta's
   Unreleased notes under `## [X.Y.Z] — date` and adding the stable AppStream
   `<release>`;
2. opens a pull request into `main` with the same notes (bullets merged after
   the beta stay Unreleased) — merge it once its checks pass;
3. pushes `vX.Y.Z`, which builds and publishes the stable release.

Re-running after a failure picks up where it stopped, for the same beta only:
a pushed `vX.Y.Z` is kept if it was made from that beta's `main` commit, and
an open or merged notes pull request or an existing notes branch if it
carries that beta's notes (commits added on top are kept; nothing is
force-pushed). Anything else stops the script for a person: a tag, branch or
open pull request from a different beta, or a notes pull request closed
without merging (reopen it, or re-run with `--new-notes-pr`).

The Mac release watcher builds the DMG while the release builds and attaches
it minutes after the release appears. The website's
download links and every installed app pick the new release up by themselves.

Before the first stable release on a platform, also run its manual checklist
in [PLATFORM-DEVELOPMENT.md](PLATFORM-DEVELOPMENT.md). Linux keeps its hands-on
Flatpak signoff ([CI.md](CI.md#user-update-contract)).

## Hotfixes

Ship a patch outside the cycle only when it really hurts:

- dictation doesn't work, or the app crashes;
- text lands in the wrong place, or wrong text is pasted;
- paying for or activating Ultra is blocked;
- a security or privacy problem.

Fix it on `main` as usual. If `main` is safe to ship, run the Beta workflow by
hand, check the beta (wait for its Mac DMG), and promote it with `--yes`
(skips the 5-day soak, not the completeness check). If
`main` holds unfinished work, cut `release/X.Y` from the stable tag, fix it
there, and tag `vX.Y.(Z+1)` from that branch.

## The Mac DMG: the Mac release watcher

The Developer ID certificate and the `wayfinder-aura` notary profile live in
the Mac Studio's login Keychain and never leave it. A LaunchAgent
(`io.wayfindercollective.aura-mac-release`, installed with
`scripts/release/install_mac_release_watcher.sh`, log
`~/Library/Logs/aura-mac-release.log`) checks GitHub every 10 minutes. When a
release from the last 7 days has no Mac DMG, it runs
`scripts/release/attach_mac_dmg.sh` for it: build from the tag, notarize,
staple, attach. When a tag's Release workflow is still running, it builds
the DMG ahead (`AURA_DMG_ONLY`), keeps it in
`~/Library/Application Support/wayfinder-aura-release/dmg`, and attaches it on
the first check after the release appears (re-checked by Gatekeeper and the
stapled ticket first; no build, so no hold). It builds one tag per run and
gives a tag 3 tries.

It shares the Mac with the local model and the host VM, so it is admitted
the way the host admits Mac CI jobs ([CI.md](CI.md)): available memory, minus
the model's unused allowance (its 160 GiB guard, or the smaller reserve in
the host grant for the model loaded right now), minus the VM's unused
commitment and the 24 GiB protected headroom, must still cover the 2 GiB
build; memory pressure must be normal, no Mac CI job running, and the Mac CI
queue not held by someone else. It holds the queue while it builds. Every
15 seconds it re-checks the build (4 GiB cap, 2-hour wall clock) and the host,
re-reading the grant each time, and stops the build if any check fails. The
hold is released only once every process of the build is gone.
The build runs as a background task (efficiency cores, throttled disk I/O) and
reuses the checkout's native whisper/llama binaries, so it is a single
PyInstaller pass plus Apple's notarization wait. Its peak memory is in the log.

Run `attach_mac_dmg.sh vX.Y.Z` by hand to (re)attach a DMG at any time.

## Mac signing secrets (optional alternative)

With these six repository secrets the Release workflow signs, notarizes and
attaches the Mac DMG itself, with no Mac-side step.
Export the Developer ID certificate as `.p12` and create an App Store Connect
API key ([packaging/macos/README.md](../packaging/macos/README.md#releasing-a-signed-dmg)),
then run, yourself, in a terminal:

```bash
scripts/release/set_macos_signing_secrets.sh DeveloperID.p12 AuthKey_XXXXXXXXXX.p8
```

It prompts for the `.p12` password and the key IDs and stores all six
secrets without printing them. Until they exist, tag builds skip the Mac job
(a DMG built without them could never be published) and the watcher attaches
it; with both in place, whichever finishes first attaches it and the watcher
skips releases that already have their DMG.
