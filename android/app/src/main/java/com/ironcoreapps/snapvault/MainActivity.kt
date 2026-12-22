package com.ironcoreapps.snapvault

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import android.util.Log
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.setContent
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import com.ironcoreapps.snapvault.core.ConnectionResult
import com.ironcoreapps.snapvault.core.ConnectionTester
import com.ironcoreapps.snapvault.core.IncomingCopier
import com.ironcoreapps.snapvault.core.LOG_TAG
import com.ironcoreapps.snapvault.core.OkHttpGitHubTransport
import com.ironcoreapps.snapvault.core.ProcessingCheck
import com.ironcoreapps.snapvault.core.RepoConfig
import com.ironcoreapps.snapvault.core.OutdatedParts
import com.ironcoreapps.snapvault.core.RepoSpec
import com.ironcoreapps.snapvault.core.UpdateCheck
import com.ironcoreapps.snapvault.core.UploadNotification
import com.ironcoreapps.snapvault.core.UploadWorker
import com.ironcoreapps.snapvault.data.QueueRecord
import com.ironcoreapps.snapvault.data.QueueStore
import com.ironcoreapps.snapvault.data.Settings
import com.ironcoreapps.snapvault.data.Status
import com.ironcoreapps.snapvault.ui.NoteScreen
import com.ironcoreapps.snapvault.ui.QueueScreen
import com.ironcoreapps.snapvault.ui.RecordDetailScreen
import com.ironcoreapps.snapvault.ui.SettingsScreen
import com.ironcoreapps.snapvault.ui.SnapvaultTheme
import com.ironcoreapps.snapvault.ui.UiMessage
import com.ironcoreapps.snapvault.ui.failureMessage
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * Launcher screen: the local queue, settings, quick notes.
 *
 * While visible the queue is re-read every 2.5 s (the state lives in files, so polling them is the
 * simplest single source of truth), and every 60 s uploaded captures are checked for an `ERROR.md`.
 */
class MainActivity : ComponentActivity() {

    private var records by mutableStateOf<List<QueueRecord>>(emptyList())
    private var loading by mutableStateOf(true)
    private var settingsOpen by mutableStateOf(false)
    private var detailKey by mutableStateOf<String?>(null)
    private var configured by mutableStateOf(false)
    private var testing by mutableStateOf(false)
    private var settingsMessage by mutableStateOf<UiMessage?>(null)
    private var outdated by mutableStateOf<OutdatedParts?>(null)
    private var checkUpdates by mutableStateOf(true)
    private var updateCheck: Job? = null
    private lateinit var noteDraft: NoteDraft
    private lateinit var settings: Settings

    private val mediaPicker = registerForActivityResult(
        ActivityResultContracts.PickMultipleVisualMedia(),
    ) { uris -> noteDraft.attach(uris, pdfOnly = false) }
    private val pdfPicker = registerForActivityResult(
        ActivityResultContracts.OpenMultipleDocuments(),
    ) { uris -> noteDraft.attach(uris, pdfOnly = true) }

    private val notificationPermission = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        // Uploads work without it; only the foreground notification stays hidden.
        if (!granted) Log.w(LOG_TAG, "notification permission denied; the upload notification may be hidden")
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        // Returning from the browser (token page) may recreate the activity: stay on Settings.
        settingsOpen = savedInstanceState?.getBoolean(STATE_SETTINGS_OPEN, false) ?: false
        noteDraft = ViewModelProvider(this)[NoteDraft::class.java]
        settings = Settings(applicationContext)
        configured = settings.isConfigured
        checkUpdates = settings.checkUpdates
        lookForUpdates()
        UploadNotification.ensureChannel(applicationContext)
        askNotificationPermission()
        sweepLeftovers()
        setContent {
            SnapvaultTheme {
                val detail = detailKey?.let { key -> records.firstOrNull { it.key == key } }
                if (detail != null) {
                    RecordDetailScreen(record = detail, back = { detailKey = null })
                } else if (noteDraft.open) {
                    NoteScreen(
                        saving = noteDraft.busy,
                        copying = noteDraft.copying,
                        text = noteDraft.text,
                        textChanged = { noteDraft.text = it },
                        attachments = noteDraft.attachments,
                        pickMedia = {
                            mediaPicker.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.ImageAndVideo))
                        },
                        pickPdf = { pdfPicker.launch(arrayOf("application/pdf")) },
                        remove = noteDraft::remove,
                        save = noteDraft::save,
                        cancel = noteDraft::cancel,
                    )
                } else if (settingsOpen) {
                    BackHandler { settingsOpen = false }
                    SettingsScreen(
                        settings = settings,
                        back = { settingsOpen = false },
                        testing = testing,
                        message = settingsMessage,
                        save = ::saveSettings,
                        test = ::testConnection,
                        outdated = outdated,
                        checkUpdates = checkUpdates,
                        setCheckUpdates = ::changeUpdateCheck,
                    )
                } else {
                    QueueScreen(
                        records = records,
                        loading = loading,
                        delete = ::delete,
                        refresh = {
                            refresh()
                            lifecycleScope.launch { checkProcessing() }
                        },
                        sendNow = ::sendNow,
                        openSettings = {
                            settingsMessage = null
                            settingsOpen = true
                        },
                        configured = configured,
                        retry = ::retry,
                        busy = records.any { it.status == Status.SENDING },
                        newNote = { noteDraft.show() },
                        open = { detailKey = it },
                    )
                }
            }
        }
        UploadWorker.start(applicationContext) // pending captures go out; WorkManager holds the network constraint
        autoRefresh()
        periodicProcessingCheck()
    }

    private companion object {
        const val STATE_SETTINGS_OPEN = "settings_open"
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(STATE_SETTINGS_OPEN, settingsOpen)
    }

    /** Android 13+: the foreground-service notification needs the permission to be visible. */
    private fun askNotificationPermission() {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
        if (checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED) return
        notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
    }

    private fun autoRefresh() {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                while (isActive) {
                    refresh()
                    delay(2_500)
                }
            }
        }
    }

    private fun periodicProcessingCheck() {
        lifecycleScope.launch {
            repeatOnLifecycle(Lifecycle.State.STARTED) {
                while (isActive) {
                    checkProcessing()
                    delay(60_000)
                }
            }
        }
    }

    private suspend fun checkProcessing() {
        val flagged = withContext(Dispatchers.IO) { runCatching { ProcessingCheck.run(applicationContext) }.getOrDefault(0) }
        if (flagged > 0) refresh()
    }

    /** Shows what the last check found, and asks GitHub again when that is more than a day old. */
    private fun lookForUpdates() {
        if (!settings.checkUpdates) {
            updateCheck?.cancel()
            outdated = null
            return
        }
        showOutdated()
        val now = System.currentTimeMillis() / 1000
        if (!UpdateCheck.isDue(settings.lastUpdateCheck, now)) return
        // Counts as today's check only once GitHub answers. Until then (offline, screen closed) wait an hour.
        settings.lastUpdateCheck = UpdateCheck.retryLater(now)
        // A running check may be about the repository that was set before.
        updateCheck?.cancel()
        updateCheck = lifecycleScope.launch {
            val found = withContext(Dispatchers.IO) {
                runCatching { UpdateCheck.fetch(OkHttpGitHubTransport(), settings.config()) }.getOrNull()
            }
            if (found == null) return@launch
            settings.lastUpdateCheck = now
            if (found.latest == null) return@launch // For example rate limited: keep what is known.
            settings.knownVersions = found
            if (settings.checkUpdates) showOutdated()
        }
    }

    private fun showOutdated() {
        val app = runCatching { packageManager.getPackageInfo(packageName, 0).versionName }.getOrNull()
        outdated = UpdateCheck.outdated(settings.knownVersions, app)
    }

    private fun changeUpdateCheck(enabled: Boolean) {
        settings.checkUpdates = enabled
        checkUpdates = enabled
        lookForUpdates()
    }

    private fun refresh() {
        lifecycleScope.launch {
            records = withContext(Dispatchers.IO) { QueueStore(applicationContext).list() }
            loading = false
        }
    }

    private fun delete(key: String) {
        lifecycleScope.launch {
            withContext(Dispatchers.IO) { QueueStore(applicationContext).delete(key) }
            refresh()
        }
    }

    private fun retry(key: String) {
        lifecycleScope.launch {
            withContext(Dispatchers.IO) { UploadWorker.retry(applicationContext, key) }
            refresh()
        }
    }

    /** Orphaned cache copies from a killed share screen. */
    private fun sweepLeftovers() {
        lifecycleScope.launch {
            val deleted = withContext(Dispatchers.IO) { IncomingCopier.sweep(applicationContext) }
            if (deleted > 0) Log.d(LOG_TAG, "swept $deleted orphaned copies")
        }
    }

    private fun sendNow() {
        if (!configured) {
            Toast.makeText(this, R.string.toast_configure_first, Toast.LENGTH_LONG).show()
            settingsMessage = null
            settingsOpen = true
            return
        }
        lifecycleScope.launch {
            withContext(Dispatchers.IO) {
                // "Send now" also gives up-to-date config errors another chance.
                QueueStore(applicationContext).requeueConfigErrors()
                UploadWorker.start(applicationContext)
            }
            Toast.makeText(this@MainActivity, R.string.toast_send_queued, Toast.LENGTH_SHORT).show()
            refresh()
        }
    }

    private fun saveSettings(repository: String, branch: String, token: String, maxFileMb: Int) {
        val spec = RepoSpec.parse(repository)
        val branchName = branch.trim().ifEmpty { Settings.DEFAULT_BRANCH }
        val typedToken = token.trim()
        settingsMessage = when {
            spec == null -> UiMessage(getString(R.string.settings_invalid_repo), false)
            !RepoSpec.isValidBranch(branchName) -> UiMessage(getString(R.string.settings_invalid_branch), false)
            typedToken.isEmpty() && settings.token.isEmpty() -> UiMessage(getString(R.string.settings_need_token), false)
            else -> null
        }
        if (settingsMessage != null || spec == null) return

        val before = settings.repository to settings.branch
        settings.repository = "${spec.first}/${spec.second}"
        settings.branch = branchName
        settings.maxFileMb = maxFileMb
        if (typedToken.isNotEmpty()) settings.token = typedToken
        configured = settings.isConfigured
        if (typedToken.isNotEmpty() || before != settings.repository to settings.branch) {
            settings.lastUpdateCheck = 0
        }
        lookForUpdates()
        settingsOpen = false
        Toast.makeText(this, R.string.toast_settings_saved, Toast.LENGTH_SHORT).show()
        lifecycleScope.launch {
            withContext(Dispatchers.IO) {
                QueueStore(applicationContext).requeueConfigErrors()
                UploadWorker.start(applicationContext)
            }
            refresh()
        }
    }

    /** Checks what is typed in the form (not only what is saved): repository access, push permission, branch. */
    private fun testConnection(repository: String, branch: String, token: String) {
        if (testing) return
        val spec = RepoSpec.parse(repository)
        val branchName = branch.trim().ifEmpty { Settings.DEFAULT_BRANCH }
        val tokenValue = token.trim().ifEmpty { settings.token }
        when {
            spec == null -> { settingsMessage = UiMessage(getString(R.string.settings_invalid_repo), false); return }
            tokenValue.isEmpty() -> { settingsMessage = UiMessage(getString(R.string.settings_need_token), false); return }
            !RepoSpec.isValidBranch(branchName) -> { settingsMessage = UiMessage(getString(R.string.settings_invalid_branch), false); return }
        }
        val config = RepoConfig(spec!!.first, spec.second, branchName, tokenValue)
        testing = true
        settingsMessage = null
        lifecycleScope.launch {
            val result = withContext(Dispatchers.IO) { ConnectionTester.run(OkHttpGitHubTransport(), config) }
            testing = false
            settingsMessage = when (result) {
                is ConnectionResult.Ok -> UiMessage(getString(R.string.test_ok, result.fullName.ifEmpty { "${config.owner}/${config.repo}" }), true)
                ConnectionResult.ReadOnly -> UiMessage(getString(R.string.test_read_only), false)
                ConnectionResult.Unverified -> UiMessage(getString(R.string.test_unverified), true)
                ConnectionResult.BranchMissing -> UiMessage(getString(R.string.test_branch_missing, config.branch), false)
                is ConnectionResult.Failed -> UiMessage(failureMessage(this@MainActivity, result.kind, result.detail), false)
            }
        }
    }
}
