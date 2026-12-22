package com.ironcoreapps.snapvault.core

import java.util.Base64
import okhttp3.OkHttpClient
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateCheckTest {

    private val transport = FakeTransport()

    private fun release(tag: String) = Reply.Http(200, "{\"tag_name\":\"$tag\",\"body\":\"notes\"}")

    private fun contents(text: String) = Reply.Http(
        200, Json.stringify(mapOf("content" to Base64.getMimeEncoder(60, "\n".toByteArray()).encodeToString(text.toByteArray()))),
    )

    private fun pyproject(version: String, name: String = "snapvault") = """
        [build-system]
        requires = ["setuptools==68.1.2"]
        version = "9.9.9"

        [project]
        name = "$name"
        version = "$version"  # current
        description = "Turn shared captures into Markdown notes in your own repository."

        [tool.other]
        version = "8.8.8"
    """.trimIndent()

    @Test
    fun versionsAreComparedAsNumbers() {
        assertTrue(UpdateCheck.isOlder("0.2.0", "0.10.0"))
        assertTrue(UpdateCheck.isOlder("0.9.9", "v1.0.0"))
        assertTrue(UpdateCheck.isOlder("0.2.0", "0.2.1"))
        assertFalse(UpdateCheck.isOlder("0.2.0", "0.2.0"))
        assertFalse(UpdateCheck.isOlder("1.0.0", "0.9.9"))
        assertFalse(UpdateCheck.isOlder("0.10.0", "0.2.0"))
    }

    @Test
    fun unreadableVersionsAreNeverOlder() {
        for (bad in listOf(null, "", "main", "0.2", "0.2.0-rc1", "1.2.3.4", "99999999999.0.0")) {
            assertFalse("$bad", UpdateCheck.isOlder(bad, "0.3.0"))
            assertFalse("$bad", UpdateCheck.isOlder("0.1.0", bad))
        }
    }

    @Test
    fun theCheckRunsAtMostOnceADay() {
        val day = 24L * 60 * 60
        val now = 1_767_270_600L
        assertTrue(UpdateCheck.isDue(0, now))
        assertFalse(UpdateCheck.isDue(now, now))
        assertFalse(UpdateCheck.isDue(now - day + 1, now))
        assertTrue(UpdateCheck.isDue(now - day, now))
        assertTrue("clock moved back", UpdateCheck.isDue(now + 1, now))
        assertFalse(UpdateCheck.isDue(UpdateCheck.retryLater(now), now + 3599))
        assertTrue(UpdateCheck.isDue(UpdateCheck.retryLater(now), now + 3600))
    }

    @Test
    fun readsBothVersions() {
        transport.releaseReply = release("v0.3.0")
        transport.getOverride = { contents(pyproject("0.2.0")) }
        assertEquals(KnownVersions("0.3.0", "0.2.0"), UpdateCheck.fetch(transport, TEST_CONFIG))
        assertEquals(listOf("pyproject.toml"), transport.gets)
    }

    @Test
    fun saysWhichPartIsOlder() {
        val old = KnownVersions("0.3.0", "0.2.0")
        val current = KnownVersions("0.3.0", "0.3.0")
        assertEquals(OutdatedParts("0.3.0", app = true, repository = true), UpdateCheck.outdated(old, "0.2.0"))
        assertEquals(OutdatedParts("0.3.0", app = false, repository = true), UpdateCheck.outdated(old, "0.3.0"))
        assertEquals(OutdatedParts("0.3.0", app = true, repository = false), UpdateCheck.outdated(current, "0.2.0"))
        assertNull(UpdateCheck.outdated(current, "0.3.0"))
        assertNull(UpdateCheck.outdated(KnownVersions("0.3.0", null), null))
        assertNull(UpdateCheck.outdated(KnownVersions(null, "0.1.0"), "0.1.0"))
    }

    @Test
    fun failuresAreSilentAndSkipTheRepository() {
        val failures = listOf(
            Reply.Http(403, "{}", rateLimited = true), Reply.Http(404, "{}"),
            Reply.Http(200, "<html>"), Reply.Http(200, "[]"), Reply.Http(200, "{\"tag_name\":7}"), release("nightly"),
        )
        for (failure in failures) {
            transport.releaseReply = failure
            assertEquals(KnownVersions(null, null), UpdateCheck.fetch(transport, TEST_CONFIG))
        }
        assertTrue(transport.gets.isEmpty())
    }

    @Test
    fun beingOfflineIsNotACheck() {
        transport.releaseReply = Reply.NetworkError("offline")
        assertNull(UpdateCheck.fetch(transport, TEST_CONFIG))
        assertTrue(transport.gets.isEmpty())
        transport.releaseReply = release("v0.3.0")
        transport.getOverride = { Reply.NetworkError("offline") }
        assertNull(UpdateCheck.fetch(transport, TEST_CONFIG))
    }

    @Test
    fun anUnreadableRepositoryStillChecksTheApp() {
        transport.releaseReply = release("v0.3.0")
        val replies = listOf(
            Reply.Http(404, "{}"), Reply.Http(401, "{}"), Reply.Http(200, "{}"), Reply.Http(200, "{\"content\":\"%\"}"),
            contents("not toml"), contents(pyproject("0.1.0", name = "other")), contents(pyproject("dev")),
        )
        for (reply in replies) {
            transport.getOverride = { reply }
            assertEquals(KnownVersions("0.3.0", null), UpdateCheck.fetch(transport, TEST_CONFIG))
        }
        assertEquals(KnownVersions("0.3.0", null), UpdateCheck.fetch(transport, null))
    }

    @Test
    fun theReleaseRequestCarriesNoTokenOrRepository() {
        val requests = mutableListOf<Request>()
        val longNotes = "x".repeat(100_000)
        val http = OkHttpClient.Builder().addInterceptor { chain ->
            requests += chain.request()
            Response.Builder().request(chain.request()).protocol(Protocol.HTTP_1_1).code(200).message("OK")
                .body("{\"body\":\"$longNotes\",\"tag_name\":\"v0.3.0\"}".toResponseBody()).build()
        }.build()
        assertEquals("0.3.0", UpdateCheck.fetch(OkHttpGitHubTransport(http), null)?.latest)
        val request = requests.single()
        assertEquals("https://api.github.com/repos/bilalfarukozdemir/snapvault/releases/latest", request.url.toString())
        assertNull(request.header("Authorization"))
        assertEquals("snapvault-android", request.header("User-Agent"))
    }
}
