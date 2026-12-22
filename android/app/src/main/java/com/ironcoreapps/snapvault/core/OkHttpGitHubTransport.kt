package com.ironcoreapps.snapvault.core

import java.io.File
import java.io.FilterOutputStream
import java.io.IOException
import java.io.OutputStream
import java.util.Base64
import java.util.concurrent.TimeUnit
import okhttp3.HttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody
import okio.BufferedSink

/**
 * [GitHubTransport] over OkHttp and `https://api.github.com`.
 *
 * Nothing here logs request headers or bodies: the `Authorization` header carries the token.
 * Uploads are streamed (file → Base64 → socket) so a 25 MB attachment never sits in memory as a
 * 33 MB string.
 */
class OkHttpGitHubTransport(
    private val http: OkHttpClient = defaultClient(),
    private val apiHost: String = "api.github.com",
) : GitHubTransport {

    override fun putFile(config: RepoConfig, path: String, payload: Payload, message: String): Reply {
        val prefix = ("{\"message\":" + Json.quote(message) + ",\"branch\":" + Json.quote(config.branch) +
            ",\"content\":\"").toByteArray(Charsets.UTF_8)
        val request = base(config, contentsUrl(config, path)).put(Base64JsonBody(prefix, payload)).build()
        return execute(request)
    }

    override fun getContents(config: RepoConfig, path: String): Reply {
        val url = contentsUrl(config, path).newBuilder().addQueryParameter("ref", config.branch).build()
        // Read in full: `sha` and `size` decide whether an existing file is ours, and for files up to 1 MB the
        // reply also carries the Base64 content. Larger files come back with an empty `content`.
        return execute(base(config, url).get().build(), MAX_CONTENTS_BODY)
    }

    override fun getRepository(config: RepoConfig): Reply = execute(base(config, repoUrl(config).build()).get().build())

    override fun getBranch(config: RepoConfig): Reply {
        val url = repoUrl(config).addPathSegment("branches").addPathSegment(config.branch).build()
        return execute(base(config, url).get().build())
    }

    override fun getLatestRelease(): Reply {
        val url = HttpUrl.Builder().scheme("https").host(apiHost)
            .addPathSegments("repos/bilalfarukozdemir/snapvault/releases/latest").build()
        // The body holds the release notes, which can be longer than MAX_BODY.
        return execute(anonymous(url).get().build(), MAX_CONTENTS_BODY)
    }

    private fun repoUrl(config: RepoConfig): HttpUrl.Builder =
        HttpUrl.Builder().scheme("https").host(apiHost)
            .addPathSegment("repos").addPathSegment(config.owner).addPathSegment(config.repo)

    private fun contentsUrl(config: RepoConfig, path: String): HttpUrl {
        val builder = repoUrl(config).addPathSegment("contents")
        path.split('/').filter { it.isNotEmpty() }.forEach { builder.addPathSegment(it) }
        return builder.build()
    }

    private fun base(config: RepoConfig, url: HttpUrl): Request.Builder =
        anonymous(url).header("Authorization", "Bearer ${config.token}")

    private fun anonymous(url: HttpUrl): Request.Builder = Request.Builder()
        .url(url)
        .header("Accept", "application/vnd.github+json")
        .header("X-GitHub-Api-Version", API_VERSION)
        .header("User-Agent", USER_AGENT)

    private fun execute(request: Request, maxBody: Long = MAX_BODY): Reply = try {
        http.newCall(request).execute().use { response ->
            val limited = response.header("Retry-After") != null ||
                response.header("X-RateLimit-Remaining") == "0"
            // peekBody caps what is buffered; only getContents needs a whole body.
            Reply.Http(response.code, response.peekBody(maxBody).string(), limited)
        }
    } catch (e: IOException) {
        Reply.NetworkError(Redact.scrub(e.message ?: e.javaClass.simpleName))
    }

    /** `{"message":…,"branch":…,"content":"<base64>"}` written without building the whole string. */
    private class Base64JsonBody(private val prefix: ByteArray, private val payload: Payload) : RequestBody() {

        private val suffix = "\"}".toByteArray(Charsets.UTF_8)

        private fun rawLength(): Long = when (payload) {
            is Payload.Bytes -> payload.bytes.size.toLong()
            is Payload.LocalFile -> payload.file.length()
        }

        override fun contentType() = "application/json; charset=utf-8".toMediaType()

        override fun contentLength(): Long = prefix.size + (rawLength() + 2) / 3 * 4 + suffix.size

        override fun writeTo(sink: BufferedSink) {
            sink.write(prefix)
            val encoder = Base64.getEncoder().wrap(NonClosing(sink.outputStream()))
            when (payload) {
                is Payload.Bytes -> encoder.write(payload.bytes)
                is Payload.LocalFile -> payload.file.inputStream().use { it.copyTo(encoder) }
            }
            encoder.close() // flushes the Base64 padding; NonClosing keeps the socket open
            sink.write(suffix)
        }
    }

    private class NonClosing(out: OutputStream) : FilterOutputStream(out) {
        override fun write(b: ByteArray, off: Int, len: Int) = out.write(b, off, len)
        override fun close() = flush()
    }

    companion object {
        private const val API_VERSION = "2022-11-28"
        private const val USER_AGENT = "snapvault-android"
        private const val MAX_BODY = 16L * 1024

        /** A 1 MB file is about 1.4 MB of Base64; directory listings fit too. */
        private const val MAX_CONTENTS_BODY = 4L * 1024 * 1024

        fun defaultClient(): OkHttpClient = OkHttpClient.Builder()
            .connectTimeout(15, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(120, TimeUnit.SECONDS) // large attachments on mobile networks
            .retryOnConnectionFailure(true)
            .build()
    }
}
