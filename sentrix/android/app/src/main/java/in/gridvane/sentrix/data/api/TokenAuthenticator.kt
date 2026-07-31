package `in`.gridvane.sentrix.data.api

import android.content.Context
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import okhttp3.Authenticator
import okhttp3.Interceptor
import okhttp3.Request
import okhttp3.Response
import okhttp3.Route
import javax.inject.Inject
import javax.inject.Singleton

/** Tokens live in EncryptedSharedPreferences, never in plain prefs. */
@Singleton
class TokenStore @Inject constructor(context: Context) {
    private val prefs = EncryptedSharedPreferences.create(
        context,
        "sentrix.tokens",
        MasterKey.Builder(context).setKeyScheme(MasterKey.KeyScheme.AES256_GCM).build(),
        EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
        EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
    )

    var accessToken: String?
        get() = prefs.getString(KEY_ACCESS, null)
        set(v) = prefs.edit().putString(KEY_ACCESS, v).apply()

    var refreshToken: String?
        get() = prefs.getString(KEY_REFRESH, null)
        set(v) = prefs.edit().putString(KEY_REFRESH, v).apply()

    fun save(pair: TokenPair) {
        prefs.edit()
            .putString(KEY_ACCESS, pair.accessToken)
            .putString(KEY_REFRESH, pair.refreshToken)
            .apply()
    }

    fun clear() = prefs.edit().clear().apply()

    val isAuthenticated: Boolean get() = accessToken != null

    private companion object {
        const val KEY_ACCESS = "access"
        const val KEY_REFRESH = "refresh"
    }
}

class AuthInterceptor @Inject constructor(
    private val store: TokenStore,
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val builder: Request.Builder = chain.request().newBuilder()
            .header("Accept", "application/json")
            .header("X-Client", "sentrix-android/1.0.0")
        store.accessToken?.let { builder.header("Authorization", "Bearer $it") }
        return chain.proceed(builder.build())
    }
}

/**
 * Refreshes on 401 and retries once.
 *
 * The mutex matters: the backend uses rotating refresh tokens with reuse
 * detection, so two concurrent refreshes would burn the same token and get
 * the entire family revoked — signing the user out for no reason.
 */
@Singleton
class TokenAuthenticator @Inject constructor(
    private val store: TokenStore,
    private val apiProvider: dagger.Lazy<SentrixApi>,
) : Authenticator {

    private val mutex = Mutex()

    override fun authenticate(route: Route?, response: Response): Request? {
        if (response.request.header("Authorization") == null) return null
        if (responseCount(response) >= 2) return null

        val refresh = store.refreshToken ?: return null

        return runBlocking {
            mutex.withLock {
                // Another thread may already have refreshed while we waited.
                val current = store.accessToken
                val failed = response.request.header("Authorization")?.removePrefix("Bearer ")
                if (current != null && current != failed) {
                    return@withLock response.request.newBuilder()
                        .header("Authorization", "Bearer $current").build()
                }
                runCatching { apiProvider.get().refresh(RefreshRequest(refresh)) }
                    .onSuccess { store.save(it) }
                    .map { pair ->
                        response.request.newBuilder()
                            .header("Authorization", "Bearer ${pair.accessToken}").build()
                    }
                    .getOrElse { store.clear(); null }
            }
        }
    }

    private fun responseCount(response: Response): Int {
        var count = 1
        var prior = response.priorResponse
        while (prior != null) { count++; prior = prior.priorResponse }
        return count
    }
}
