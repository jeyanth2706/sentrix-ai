package `in`.gridvane.sentrix.ui.dashboard

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.DailyBrief
import `in`.gridvane.sentrix.data.api.SentrixApi
import `in`.gridvane.sentrix.data.db.CachedSite
import `in`.gridvane.sentrix.data.db.SentrixDatabase
import kotlinx.coroutines.flow.*
import kotlinx.coroutines.launch
import javax.inject.Inject

data class DashboardState(
    val loading: Boolean = true,
    val brief: DailyBrief? = null,
    val sites: List<CachedSite> = emptyList(),
    val offline: Boolean = false,
    val error: String? = null,
)

@HiltViewModel
class DashboardViewModel @Inject constructor(
    private val api: SentrixApi,
    private val db: SentrixDatabase,
) : ViewModel() {

    private val _state = MutableStateFlow(DashboardState())
    val state: StateFlow<DashboardState> = _state.asStateFlow()

    init {
        // Cache first so the screen paints instantly, then refresh.
        viewModelScope.launch {
            db.siteDao().observeAll().collect { cached ->
                _state.update { it.copy(sites = cached, loading = false) }
            }
        }
        refresh()
    }

    fun refresh() = viewModelScope.launch {
        try {
            val brief = api.dailyBrief()
            val sites = api.sites().data
            db.siteDao().upsertAll(
                sites.map {
                    CachedSite(
                        id = it.id, name = it.name,
                        healthScore = it.health?.score, grade = it.health?.grade,
                        channelsConnected = it.counts.channelsConnected,
                        channelsAi = it.counts.channelsAi,
                    )
                }
            )
            _state.update { it.copy(brief = brief, loading = false, offline = false, error = null) }
        } catch (e: Exception) {
            // Degrade to cache rather than showing an empty screen. The user
            // still needs to see the estate they had a minute ago.
            _state.update {
                it.copy(loading = false, offline = true,
                        error = "Showing cached data — could not reach the server.")
            }
        }
    }
}
