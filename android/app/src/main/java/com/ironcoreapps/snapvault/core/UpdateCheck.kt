package com.ironcoreapps.snapvault.core

import java.util.Base64

/** What the last check learned. A null version could not be read. */
data class KnownVersions(val latest: String?, val repository: String?)

/** Which parts are older than the latest release. */
data class OutdatedParts(val latest: String, val app: Boolean, val repository: Boolean)

/**
 * Compares the app and the user's repository with the latest snapvault release. The two are updated
 * separately: the app is an APK and the repository is a copy of the template.
 *
 * Every failure (offline, rate limit, unreadable version) means "nothing to report".
 */
object UpdateCheck {

    const val RELEASES_PAGE = "https://github.com/bilalfarukozdemir/snapvault/releases/latest"
    private const val INTERVAL_SECONDS = 24L * 60 * 60
    private const val RETRY_SECONDS = 60L * 60
    private const val VERSION_FILE = "pyproject.toml"

    private val VERSION = Regex("^v?(\\d{1,6})\\.(\\d{1,6})\\.(\\d{1,6})$")
    private val TOML_TABLE = Regex("^\\[([^\\[\\]]+)]")
    private val TOML_TEXT = Regex("^(name|version)\\s*=\\s*[\"']([^\"']*)[\"']")

    /** At most once a day. A clock that was moved back does not block the check for good. */
    fun isDue(lastCheck: Long, now: Long): Boolean = now - lastCheck !in 0 until INTERVAL_SECONDS

    /** The last check to store so that the next one is due in an hour. */
    fun retryLater(now: Long): Long = now - INTERVAL_SECONDS + RETRY_SECONDS

    /**
     * Call from an IO dispatcher. [config] is null until the repository is set up. Returns null when
     * GitHub was not reached, so that being offline does not use up the check of the day.
     */
    fun fetch(transport: GitHubTransport, config: RepoConfig?): KnownVersions? {
        val release = transport.getLatestRelease()
        if (release is Reply.NetworkError) return null
        val latest = releaseVersion(release)
        // Without a release there is nothing to compare with, so the repository is not asked.
        if (latest == null || config == null) return KnownVersions(latest, null)
        val file = transport.getContents(config, VERSION_FILE)
        if (file is Reply.NetworkError) return null
        return KnownVersions(latest, repositoryVersion(file))
    }

    /** Null when everything known is up to date. */
    fun outdated(known: KnownVersions, app: String?): OutdatedParts? {
        val latest = known.latest ?: return null
        val parts = OutdatedParts(latest, isOlder(app, latest), isOlder(known.repository, latest))
        return parts.takeIf { it.app || it.repository }
    }

    fun isOlder(version: String?, than: String?): Boolean {
        val left = parse(version) ?: return false
        val right = parse(than) ?: return false
        return left.zip(right).firstOrNull { (a, b) -> a != b }?.let { (a, b) -> a < b } ?: false
    }

    private fun parse(version: String?): List<Int>? =
        version?.let { VERSION.matchEntire(it.trim()) }?.groupValues?.drop(1)?.map(String::toInt)

    private fun releaseVersion(reply: Reply): String? =
        (json(reply)?.get("tag_name") as? String)?.takeIf { parse(it) != null }?.removePrefix("v")

    private fun repositoryVersion(reply: Reply): String? {
        val content = json(reply)?.get("content") as? String ?: return null
        val text = runCatching { String(Base64.getMimeDecoder().decode(content), Charsets.UTF_8) }.getOrNull()
        return text?.let(::projectVersion)
    }

    /** `version` from the `[project]` table, but only when the project is snapvault. */
    fun projectVersion(toml: String): String? {
        var table = ""
        val project = mutableMapOf<String, String>()
        for (line in toml.lineSequence().map(String::trim)) {
            TOML_TABLE.find(line)?.let { table = it.groupValues[1].trim() }
            if (table == "project") TOML_TEXT.find(line)?.let { project[it.groupValues[1]] = it.groupValues[2] }
        }
        return project["version"]?.takeIf { project["name"] == "snapvault" && parse(it) != null }
    }

    @Suppress("UNCHECKED_CAST")
    private fun json(reply: Reply): Map<String, Any?>? {
        if (reply !is Reply.Http || reply.code != 200) return null
        return runCatching { Json.parse(reply.body) as? Map<String, Any?> }.getOrNull()
    }
}
