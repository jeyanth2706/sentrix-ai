package `in`.gridvane.sentrix.ui.ask

import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.CopilotRequest
import `in`.gridvane.sentrix.data.api.CopilotResponse
import `in`.gridvane.sentrix.data.api.SearchRequest
import `in`.gridvane.sentrix.data.api.SearchResponse
import `in`.gridvane.sentrix.data.api.SentrixApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

sealed interface AskResult {
    data class Footage(val response: SearchResponse) : AskResult
    data class Operational(val response: CopilotResponse) : AskResult
    data class Failed(val message: String) : AskResult
}

data class AskState(
    val query: String = "",
    val busy: Boolean = false,
    val result: AskResult? = null,
)

@HiltViewModel
class AskViewModel @Inject constructor(
    private val api: SentrixApi,
) : ViewModel() {

    private val _state = MutableStateFlow(AskState())
    val state: StateFlow<AskState> = _state.asStateFlow()

    // Operational questions go to the Copilot; everything else searches
    // footage. The user should never have to know the difference.
    private val operational = Regex(
        "offline|down|not working|why is|health|status|report|disk|fail",
        RegexOption.IGNORE_CASE,
    )

    fun onQueryChange(q: String) = _state.update { it.copy(query = q) }

    fun ask(query: String = _state.value.query) {
        if (query.isBlank()) return
        _state.update { it.copy(busy = true, result = null, query = query) }
        viewModelScope.launch {
            val result = runCatching {
                if (operational.containsMatchIn(query)) {
                    AskResult.Operational(api.copilot(CopilotRequest(message = query)))
                } else {
                    AskResult.Footage(api.search(SearchRequest(query = query)))
                }
            }.getOrElse { e ->
                AskResult.Failed(
                    e.message ?: "Could not reach the server. Check your connection."
                )
            }
            _state.update { it.copy(busy = false, result = result) }
        }
    }
}
