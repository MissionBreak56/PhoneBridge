package com.phonebridge

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class AppUpdaterTest {
    @Test
    fun comparesStableVersionsNumerically() {
        assertTrue(AppUpdater.isNewerVersion("v3.1.1", "3.1.0"))
        assertTrue(AppUpdater.isNewerVersion("3.2.0", "3.1.9"))
        assertTrue(AppUpdater.isNewerVersion("4.0.0", "3.99.99"))
        assertFalse(AppUpdater.isNewerVersion("3.1.0", "3.1.0"))
        assertFalse(AppUpdater.isNewerVersion("3.0.9", "3.1.0"))
        assertFalse(AppUpdater.isNewerVersion("not-a-version", "3.1.0"))
    }

    @Test
    fun stableReleaseIsNewerThanItsPrerelease() {
        assertTrue(AppUpdater.isNewerVersion("3.1.0", "3.1.0-rc1"))
        assertFalse(AppUpdater.isNewerVersion("3.1.0-rc2", "3.1.0"))
        assertTrue(AppUpdater.isNewerVersion("3.1.0-rc2", "3.1.0-rc1"))
    }

    @Test
    fun sha256DigestMustHaveExpectedFormat() {
        val expected = "ab".repeat(32)
        assertEquals(expected, AppUpdater.parseSha256Digest("sha256:$expected"))
        assertEquals(expected, AppUpdater.parseSha256Digest("sha256:${expected.uppercase()}"))
        assertNull(AppUpdater.parseSha256Digest(expected))
        assertNull(AppUpdater.parseSha256Digest("sha512:$expected"))
        assertNull(AppUpdater.parseSha256Digest("sha256:abcd"))
    }
}
