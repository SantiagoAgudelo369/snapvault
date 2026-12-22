package com.ironcoreapps.snapvault.core

import com.ironcoreapps.snapvault.data.FileDraft
import com.ironcoreapps.snapvault.data.QueueRecord
import java.io.File
import java.util.Locale

/**
 * In-memory [GitHubTransport]: records every call, "commits" successful PUTs and answers GETs
 * from what was committed. Behaviour is scripted through the handlers.
 */
class FakeTransport : GitHubTransport {

    class Attempt(val path: String, val bytes: ByteArray, val message: String, val reply: Reply)

    /** Every PUT attempt, successful or not, in order. */
    val attempts = mutableListOf<Attempt>()

    /** Paths of successful PUTs, in commit order. */
    val committed = mutableListOf<String>()

    /** Extra paths for which GET contents answers 200 (e.g. a processed-ID record). */
    val existing = mutableSetOf<String>()

    /** Every GET contents path asked for. */
    val gets = mutableListOf<String>()

    /** Decides the reply to a PUT: (zero-based attempt number, path) → reply. */
    var putHandler: (Int, String) -> Reply = { _, _ -> Reply.Http(201, "{}") }
    var repositoryReply: Reply = Reply.Http(200, "{}")
    var branchReply: Reply = Reply.Http(200, "{}")

    override fun putFile(config: RepoConfig, path: String, payload: Payload, message: String): Reply {
        val bytes = when (payload) {
            is Payload.Bytes -> payload.bytes
            is Payload.LocalFile -> payload.file.readBytes()
        }
        val reply = putHandler(attempts.size, path)
        attempts += Attempt(path, bytes, message, reply)
        if (reply is Reply.Http && reply.code in 200..299) committed += path
        return reply
    }

    /** Files that exist in the repository with known content (their `sha`/`size` are reported). */
    val existingBytes = mutableMapOf<String, ByteArray>()

    /** Set to make every GET of this path fail like that. */
    var getOverride: ((String) -> Reply?)? = null

    override fun getContents(config: RepoConfig, path: String): Reply {
        gets += path
        getOverride?.invoke(path)?.let { return it }
        val bytes = existingBytes[path]
            ?: committed.lastOrNull { it == path }?.let { p -> attempts.last { it.path == p && it.reply is Reply.Http && it.reply.code in 200..299 }.bytes }
        if (bytes != null) {
            return Reply.Http(200, "{\"sha\":\"${Hashing.gitBlobSha1(bytes)}\",\"size\":${bytes.size}}")
        }
        if (path in existing) return Reply.Http(200, "{}")
        val all = committed + existing + existingBytes.keys
        val children = all.filter { it.startsWith("$path/") }.map { it.removePrefix("$path/").substringBefore('/') }
        if (children.isNotEmpty()) { // a directory
            return Reply.Http(200, Json.stringify(children.distinct().map { mapOf("name" to it) }))
        }
        return Reply.Http(404, "{\"message\":\"Not Found\"}")
    }

    override fun getRepository(config: RepoConfig): Reply = repositoryReply
    override fun getBranch(config: RepoConfig): Reply = branchReply

    var releaseReply: Reply = Reply.NetworkError("offline")
    override fun getLatestRelease(): Reply = releaseReply

    fun bytesOf(path: String): ByteArray = attempts.last { it.path == path && it.reply is Reply.Http && it.reply.code in 200..299 }.bytes
}

val TEST_CONFIG = RepoConfig("octo", "vault", "main", "ghp_TESTTOKEN_not_real")
val TEST_CLIENT = ClientInfo("snapvault-android", "1.2.3", "android")

/** A queue record whose attachments are real temp files, already "prepared" (size + hash set). */
fun preparedRecord(
    dir: File,
    files: Map<String, ByteArray> = emptyMap(),
    text: String? = null,
    note: String = "",
    sourceApp: String? = null,
    nowSeconds: Long = 1_767_270_600L, // 2026-01-01T12:30:00Z
    hexId: String = "a1b2c3d4",
): QueueRecord {
    val drafts = files.entries.mapIndexed { index, (name, content) ->
        // Local file names are independent of the attachment name (which may be hostile or duplicated).
        val file = File(dir, "local-$index").apply { writeBytes(content) }
        FileDraft(file.absolutePath, name, mimeFor(name), content.size.toLong())
    }
    val record = QueueRecord.newCapture(text, null, note, sourceApp, drafts, nowSeconds, hexId)
    return record.copy(
        files = record.files.map { it.copy(prepared = true, sha256 = Hashing.sha256Hex(File(it.path))) },
    )
}

private fun mimeFor(name: String) = when (name.substringAfterLast('.').lowercase(Locale.ROOT)) {
    "jpg" -> "image/jpeg"
    "pdf" -> "application/pdf"
    else -> "application/octet-stream"
}

/**
 * Validates a parsed `capture.json` against spec/capture.schema.json and SPEC.md, including the
 * rules the JSON Schema cannot express (unique names ignoring case, reserved names, 255 bytes).
 * Returns the list of violations; empty means valid. Additionally rejects unknown top-level keys,
 * because a client should emit exactly the documented fields.
 */
object SchemaCheck {

    private val ID = Regex("^[0-9a-f]{8}$")
    private val CREATED = Regex("^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$")
    private val URL = Regex("^https?://(?:[^\\s/?#@]+@)?(?:\\[[0-9a-fA-F:.]+\\]|[^\\s/?#:@\\[\\]]+)(?::[0-9]+)?(?:[/?#]\\S*)?$")
    private val SHA = Regex("^[0-9a-f]{64}$")
    private val NAME = Regex("^[^/\\\\\\u0000-\\u001f\\u007f]+$")
    private val DIR = Regex("^([0-9]{8}T[0-9]{6}Z)-([0-9a-f]{8})$")
    private val KNOWN = setOf("schema_version", "id", "created_at", "client", "kind", "url", "text", "note", "source_app", "files")
    private val RESERVED = setOf(".", "..", "ready", "capture.json", "error.md")

    @Suppress("UNCHECKED_CAST")
    fun validate(manifest: Map<String, Any?>, dirName: String? = null): List<String> {
        val errors = mutableListOf<String>()
        fun bad(message: String) { errors += message }

        for (key in manifest.keys) if (key !in KNOWN) bad("unknown key $key")
        for (key in listOf("schema_version", "id", "created_at", "client", "kind", "files")) {
            if (key !in manifest) bad("missing $key")
        }
        if (manifest["schema_version"] != 1L) bad("schema_version must be 1")
        val id = manifest["id"]
        if (id !is String || !ID.matches(id)) bad("bad id: $id")
        val created = manifest["created_at"]
        if (created !is String || !CREATED.matches(created)) bad("bad created_at: $created")

        val client = manifest["client"] as? Map<String, Any?>
        if (client == null) bad("client must be an object") else {
            for (key in listOf("name", "version", "platform")) {
                val value = client[key]
                if (value !is String || value.isEmpty()) bad("client.$key must be a nonempty string")
            }
        }

        val kind = manifest["kind"]
        if (kind !in listOf("url", "text", "file")) bad("bad kind: $kind")
        for (key in listOf("url", "text", "note", "source_app")) {
            if (key in manifest && manifest[key] !is String) bad("$key must be a string")
        }
        (manifest["url"] as? String)?.let { if (!URL.matches(it)) bad("bad url: $it") }

        val files = manifest["files"] as? List<Any?>
        if (files == null) bad("files must be an array") else {
            val seen = mutableSetOf<String>()
            for ((i, entry) in files.withIndex()) {
                val f = entry as? Map<String, Any?>
                if (f == null) { bad("files[$i] must be an object"); continue }
                for (key in listOf("name", "mime", "size", "sha256")) if (key !in f) bad("files[$i] missing $key")
                val name = f["name"] as? String
                if (name == null || name.isEmpty() || !NAME.matches(name)) bad("files[$i] bad name: $name")
                if (name != null) {
                    if (name.lowercase(Locale.ROOT) in RESERVED) bad("files[$i] reserved name: $name")
                    if (name.toByteArray(Charsets.UTF_8).size > 255) bad("files[$i] name longer than 255 bytes")
                    if (!seen.add(name.lowercase(Locale.ROOT))) bad("files[$i] duplicate name ignoring case: $name")
                }
                val mime = f["mime"]
                if (mime !is String || mime.isEmpty()) bad("files[$i] bad mime")
                val size = f["size"]
                if (size !is Long || size < 0) bad("files[$i] bad size: $size")
                val sha = f["sha256"]
                if (sha !is String || !SHA.matches(sha)) bad("files[$i] bad sha256")
            }
            if (kind == "file" && files.isEmpty()) bad("kind file needs at least one attachment")
        }
        if (kind == "url" && "url" !in manifest) bad("kind url needs url")
        if (kind == "text" && "text" !in manifest) bad("kind text needs text")

        if (dirName != null) {
            val match = DIR.matchEntire(dirName)
            if (match == null) bad("bad directory name: $dirName") else {
                if (match.groupValues[2] != id) bad("directory id differs from manifest id")
                val compact = (created as? String)?.replace("-", "")?.replace(":", "")
                if (compact != match.groupValues[1]) bad("directory timestamp differs from created_at")
            }
        }
        return errors
    }
}
