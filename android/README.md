# snapvault for Android

Share anything from your phone (links, text, images, videos, PDFs) to **snapvault**. The app
commits it to your own GitHub repository under `inbox/`, where the snapvault GitHub Action turns
it into a note. There is no server in between: the phone talks to the GitHub Contents API with a
token you create yourself.

The inbox format is defined in [`../SPEC.md`](../SPEC.md) and
[`../spec/capture.schema.json`](../spec/capture.schema.json).

## How a capture is uploaded

For every share the app writes `inbox/<YYYYMMDDTHHMMSSZ>-<8 hex>/` in the configured repository
and branch, one `PUT /repos/{owner}/{repo}/contents/{path}` per file, commit message
`snapvault: capture <id>`:

1. the attachments,
2. `capture.json`,
3. an empty `READY` file, **last**.

- **Offline / flaky network:** captures wait in a local queue; a WorkManager job uploads them when
  a connection exists. Transient failures (network, HTTP 5xx, 409/422, rate limit) are retried
  with exponential backoff (starting at 30 s).
- **Resuming:** which files are already uploaded is stored per capture, so an interrupted upload
  continues at the first missing file. The ID and payload never change between attempts.
- **Size limit:** 25 MB (25,000,000 bytes) per file by default, the same default as the Action's
  `max_file_mb`. If you changed that on the Action side, change **Max file size** in Settings to
  match. Larger images and videos are shrunk on the phone first (image: smaller resolution, then
  lower JPEG quality; video: re-encoded to fit). If a file still does not fit, the capture is
  marked as failed with a clear message; PDFs and other files are never altered.
  The app also limits each capture to 100 attachments and each incoming share to 200 MB.
- **Errors you have to act on:** 401 (bad or expired token), 403 (token may not write), 404
  (repository or branch not found). They are shown on the capture, and saving corrected settings
  puts those captures back in the queue.
- **Processing errors:** if the Action leaves an `ERROR.md` in a capture's inbox folder, the
  capture is flagged in the list.

## Install the signed APK

Android 8.0 or later is required. There is no app store release.

1. Download the signed APK from [GitHub Releases](../../../releases).
2. Verify the SHA-256 file digest against the digest shown for the release asset.
   Run `sha256sum app-release.apk` (Linux) or `shasum -a 256 app-release.apk`
   (macOS), using the downloaded APK filename.
3. With Android SDK Build Tools installed, run
   `apksigner verify --print-certs app-release.apk`. Check that verification
   succeeds and the signer certificate SHA-256 digest matches:

   `887bf06002aa0336f8390b5d375e1377f81956d668f37681eb41acd4cf4692d1`

4. Open the APK on your phone. If prompted, allow **Install unknown apps** for
   the app opening the APK. Install snapvault, then disable that permission.

Debug and release APKs use different signing certificates. Android cannot
install one over the other. Uninstall the existing build before switching
signatures. Uninstalling removes its local settings and queued captures.

## Build

Use JDK 21 and the Android SDK (API 36). AGP 8.7 requires at least JDK 17.
Point Gradle at the SDK with `ANDROID_HOME`
or a `local.properties` file containing `sdk.dir=/path/to/Android/Sdk` (that file is git-ignored).

From the repository root:

```sh
cd android
./gradlew testDebugUnitTest assembleDebug
```

Run subsequent Gradle commands from `android/`. The debug APK is written to
`app/build/outputs/apk/debug/app-debug.apk`. Add `--offline` if the
dependencies are already in your Gradle cache and you have no network.

### Release signing (optional)

`./gradlew assembleRelease` produces an **unsigned** APK unless all of these environment
variables are set:

| Variable | Meaning |
| --- | --- |
| `SNAPVAULT_KEYSTORE` | path to your keystore file |
| `SNAPVAULT_KEYSTORE_PASSWORD` | keystore password |
| `SNAPVAULT_KEY_ALIAS` | key alias |
| `SNAPVAULT_KEY_PASSWORD` | key password (defaults to the keystore password) |

No signing material is stored in the repository.

### Install the debug build

Install the debug APK on your phone and open **snapvault** (Android 8.0 or later).
With USB debugging enabled, run from `android/`:

```sh
adb install -r app/build/outputs/apk/debug/app-debug.apk
```

## Create the GitHub token

Use a **fine-grained personal access token** limited to the one repository:

1. GitHub → *Settings* → *Developer settings* → *Personal access tokens* → *Fine-grained tokens*
   → *Generate new token*.
2. *Repository access*: **Only select repositories** → choose your snapvault repository.
3. *Permissions* → *Repository permissions* → **Contents: Read and write**. (Metadata: Read is
   added automatically; nothing else is needed.)
4. Choose an expiration, generate, and copy the token (it starts with `github_pat_`).

The token is stored on the phone encrypted with an AES-256/GCM key held in the Android Keystore;
it is never written to SharedPreferences in clear text and never logged. If you ever lose the
phone, revoke the token on GitHub.

## Configure

1. Open **Settings** (gear icon) and enter:
   - **Repository**: `owner/repo` (a pasted `https://github.com/owner/repo` URL also works),
   - **Branch**: the branch to receive captures (default `main`). The workflow runs
     on pushes to `inbox/**` on any branch.
   - **Fine-grained token**: the token from above,
   - **Max file size (MB)**: leave at 25 unless you changed `max_file_mb`.
2. Tap **Test connection**: it calls `GET /repos/{owner}/{repo}` and checks that the repository
   is reachable and that pushing is allowed, then checks the branch. (For fine-grained tokens
   GitHub reports the *account's* permission on the repository; a token without *Contents:
   Read and write* is only noticed on the first upload, as a 403 on the capture.)
3. Tap **Save**. Queued captures start uploading.
4. Share a link from any app and choose **snapvault**, or select text and choose
   **Send to snapvault**, or use the **Note** button inside the app.

## New versions

At most once a day, when you open the app, it asks GitHub for the latest snapvault release. If
the app, your repository or both are older, Settings shows a notice that opens the release page.
Nothing is downloaded or installed, and the request for the release carries no token or user data.
The repository version is read from `pyproject.toml` in your repository with your own token.

The app and your repository are updated separately. See
[Update your repository](../README.md#update-your-repository). After an update the notice can stay
until the next daily check. Saving another repository or token
checks again. If GitHub was not reached, opening the app an hour later tries again. Turn off **Check for new versions** in Settings to stop asking.

## Project layout

```
app/src/main/java/com/ironcoreapps/snapvault/
  MainActivity.kt, ShareActivity.kt, NoteDraft.kt   screens entry points
  core/   upload logic (CaptureUploader, ManifestBuilder, ErrorClassifier, GitHubTransport, shrinkers, worker)
  data/   queue storage, settings, token vault (Android Keystore)
  ui/     Jetpack Compose screens
app/src/test/...                                    JVM unit tests (no device needed)
```

`GitHubTransport` is the only door to the network. Unit tests use an in-memory fake instead of an
HTTP mocking library, so the upload order, resuming, error classification and the generated
`capture.json` (checked against the schema rules) are tested without a network.

## Languages

UI strings are in `app/src/main/res/values/strings.xml` (English) with Turkish
(`values-tr/`) and Spanish (`values-es/`) translations.

## License

MIT, like the rest of the repository.
