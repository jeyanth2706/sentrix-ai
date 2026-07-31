package `in`.gridvane.sentrix.di

import android.content.Context
import androidx.room.Room
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import `in`.gridvane.sentrix.BuildConfig
import `in`.gridvane.sentrix.data.api.AuthInterceptor
import `in`.gridvane.sentrix.data.api.SentrixApi
import `in`.gridvane.sentrix.data.api.TokenAuthenticator
import `in`.gridvane.sentrix.data.api.TokenStore
import `in`.gridvane.sentrix.data.db.SentrixDatabase
import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.logging.HttpLoggingInterceptor
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.util.concurrent.TimeUnit
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object AppModule {

    @Provides @Singleton
    fun json(): Json = Json {
        ignoreUnknownKeys = true      // tolerate additive API changes
        coerceInputValues = true
        explicitNulls = false
    }

    @Provides @Singleton
    fun tokenStore(@ApplicationContext ctx: Context) = TokenStore(ctx)

    @Provides @Singleton
    fun okHttp(
        auth: AuthInterceptor,
        authenticator: TokenAuthenticator,
    ): OkHttpClient = OkHttpClient.Builder()
        .addInterceptor(auth)
        .authenticator(authenticator)
        .apply {
            if (BuildConfig.DEBUG) {
                addInterceptor(HttpLoggingInterceptor().apply {
                    level = HttpLoggingInterceptor.Level.BASIC
                })
            }
        }
        // Indian sites often sit on congested links; be patient but bounded.
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(45, TimeUnit.SECONDS)
        .writeTimeout(30, TimeUnit.SECONDS)
        .retryOnConnectionFailure(true)
        .build()

    @Provides @Singleton
    fun retrofit(client: OkHttpClient, json: Json): Retrofit = Retrofit.Builder()
        .baseUrl(BuildConfig.API_BASE_URL.removeSuffix("/") + "/")
        .client(client)
        .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
        .build()

    @Provides @Singleton
    fun api(retrofit: Retrofit): SentrixApi = retrofit.create(SentrixApi::class.java)

    @Provides @Singleton
    fun database(@ApplicationContext ctx: Context): SentrixDatabase =
        Room.databaseBuilder(ctx, SentrixDatabase::class.java, "sentrix.db")
            .fallbackToDestructiveMigration()
            .build()
}
