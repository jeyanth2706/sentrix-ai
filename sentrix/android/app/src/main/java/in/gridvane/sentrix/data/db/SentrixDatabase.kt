package `in`.gridvane.sentrix.data.db

import androidx.room.*
import kotlinx.coroutines.flow.Flow

/**
 * Offline-first cache.
 *
 * Room is the source of truth for the UI; the network updates Room. The app
 * must stay fully navigable with no signal — a guard doing rounds in a
 * basement still needs the camera list and the last known health.
 */

@Entity(tableName = "cached_sites")
data class CachedSite(
    @PrimaryKey val id: String,
    val name: String,
    val healthScore: Int?,
    val grade: String?,
    val channelsConnected: Int,
    val channelsAi: Int,
    val updatedAt: Long = System.currentTimeMillis(),
)

@Entity(tableName = "cached_devices")
data class CachedDevice(
    @PrimaryKey val id: String,
    val siteId: String,
    val displayName: String,
    val manufacturer: String?,
    val model: String?,
    val state: String,
    val ipAddress: String?,
    val lastSeenAt: String?,
    val credIsWeak: Boolean,
    val updatedAt: Long = System.currentTimeMillis(),
)

@Entity(tableName = "cached_events")
data class CachedEvent(
    @PrimaryKey val id: String,
    val channelName: String?,
    val skillId: String,
    val occurredAt: String,
    val severity: String,
    val confidence: Double,
    val explanation: String?,
    val feedback: String?,
    val synced: Boolean = true,
)

/** Actions taken offline, replayed on reconnect. */
@Entity(tableName = "pending_actions")
data class PendingAction(
    @PrimaryKey(autoGenerate = true) val id: Long = 0,
    val kind: String,
    val payload: String,
    val createdAt: Long = System.currentTimeMillis(),
    val attempts: Int = 0,
)

@Dao
interface SiteDao {
    @Query("SELECT * FROM cached_sites ORDER BY healthScore ASC")
    fun observeAll(): Flow<List<CachedSite>>

    @Upsert suspend fun upsertAll(sites: List<CachedSite>)
    @Query("DELETE FROM cached_sites") suspend fun clear()
}

@Dao
interface DeviceDao {
    @Query("SELECT * FROM cached_devices WHERE siteId = :siteId ORDER BY displayName")
    fun observeBySite(siteId: String): Flow<List<CachedDevice>>

    @Query("SELECT * FROM cached_devices WHERE state IN ('offline','degraded')")
    fun observeProblems(): Flow<List<CachedDevice>>

    @Upsert suspend fun upsertAll(devices: List<CachedDevice>)
}

@Dao
interface EventDao {
    @Query("SELECT * FROM cached_events ORDER BY occurredAt DESC LIMIT :limit")
    fun observeRecent(limit: Int = 100): Flow<List<CachedEvent>>

    @Upsert suspend fun upsertAll(events: List<CachedEvent>)

    @Query("UPDATE cached_events SET feedback = :verdict, synced = 0 WHERE id = :id")
    suspend fun markFeedbackLocally(id: String, verdict: String)
}

@Dao
interface PendingActionDao {
    @Insert suspend fun enqueue(action: PendingAction)
    @Query("SELECT * FROM pending_actions ORDER BY createdAt LIMIT 50")
    suspend fun pending(): List<PendingAction>
    @Delete suspend fun remove(action: PendingAction)
    @Query("UPDATE pending_actions SET attempts = attempts + 1 WHERE id = :id")
    suspend fun recordAttempt(id: Long)
}

@Database(
    entities = [CachedSite::class, CachedDevice::class, CachedEvent::class, PendingAction::class],
    version = 1,
    exportSchema = true,
)
abstract class SentrixDatabase : RoomDatabase() {
    abstract fun siteDao(): SiteDao
    abstract fun deviceDao(): DeviceDao
    abstract fun eventDao(): EventDao
    abstract fun pendingActionDao(): PendingActionDao
}
