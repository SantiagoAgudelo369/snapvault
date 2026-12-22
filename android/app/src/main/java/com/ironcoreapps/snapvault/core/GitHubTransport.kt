package com.ironcoreapps.snapvault.core

import java.io.File

/** Content of one file to create through the Contents API. */
sealed interface Payload {
    class Bytes(val bytes: ByteArray) : Payload
    class LocalFile(val file: File) : Payload
}

/** Outcome of one HTTP exchange with GitHub, before any interpretation. */
sealed interface Reply {
    /** [rateLimited] is true when the response says the rate limit is exhausted or asks to wait. */
    data class Http(val code: Int, val body: String = "", val rateLimited: Boolean = false) : Reply

    /** DNS failure, timeout, connection reset, … — nothing reached the server or no answer came back. */
    data class NetworkError(val message: String) : Reply
}

/**
 * The only door to GitHub. The OkHttp implementation lives in [OkHttpGitHubTransport]; tests use
 * a fake, which is why no HTTP mocking library is needed.
 *
 * Paths are repository-relative (`inbox/<dir>/capture.json`).
 */
interface GitHubTransport {
    /** `PUT /repos/{owner}/{repo}/contents/{path}` creating a new file on [RepoConfig.branch]. */
    fun putFile(config: RepoConfig, path: String, payload: Payload, message: String): Reply

    /** `GET /repos/{owner}/{repo}/contents/{path}?ref={branch}`: 200 if it exists, 404 if not. */
    fun getContents(config: RepoConfig, path: String): Reply

    /** `GET /repos/{owner}/{repo}`: access check; the body carries the `permissions` object. */
    fun getRepository(config: RepoConfig): Reply

    /** `GET /repos/{owner}/{repo}/branches/{branch}`: 404 if the branch does not exist. */
    fun getBranch(config: RepoConfig): Reply

    /** The latest public snapvault release. Sent without the user's token or any other user data. */
    fun getLatestRelease(): Reply
}
