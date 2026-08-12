package `in`.gridvane.sentrix.ui.incidents

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.Notification
import `in`.gridvane.sentrix.data.api.SentrixApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

data class NotificationsState(
    val loading: Boolean = true,
    val notifications: List<Notification> = emptyList(),
    val unread: Int = 0,
    val unreadOnly: Boolean = false,
    val error: String? = null,
)

/**
 * Notification inbox.
 *
 * Read state is authoritative on the server — it is per user and audited — so
 * marking read is optimistic in the UI but reconciled from the response.
 */
@HiltViewModel
class NotificationsViewModel @Inject constructor(
    private val api: SentrixApi,
) : ViewModel() {

    private val _state = MutableStateFlow(NotificationsState())
    val state: StateFlow<NotificationsState> = _state.asStateFlow()

    init { refresh() }

    fun setUnreadOnly(value: Boolean) {
        _state.update { it.copy(unreadOnly = value) }
        refresh()
    }

    fun refresh() = viewModelScope.launch {
        val unreadOnly = _state.value.unreadOnly
        _state.update { it.copy(loading = true) }
        runCatching {
            val page = api.notifications(unreadOnly = if (unreadOnly) true else null, limit = 50)
            val counts = runCatching { api.notificationCounts() }.getOrNull()
            page.data to (counts?.unread ?: page.data.count { it.readAt == null })
        }.onSuccess { (rows, unread) ->
            _state.update {
                it.copy(notifications = rows, unread = unread, loading = false, error = null)
            }
        }.onFailure { e ->
            _state.update {
                it.copy(loading = false, error = e.message ?: "Could not reach the server.")
            }
        }
    }

    fun markRead(id: String) = viewModelScope.launch {
        runCatching { api.markNotificationRead(id) }
            .onSuccess { updated ->
                _state.update { s ->
                    s.copy(
                        notifications = s.notifications.map { if (it.id == id) updated else it },
                        unread = (s.unread - 1).coerceAtLeast(0),
                    )
                }
            }
            .onFailure { refresh() }
    }

    fun markAllRead() = viewModelScope.launch {
        runCatching { api.markAllNotificationsRead() }
        refresh()
    }
}
