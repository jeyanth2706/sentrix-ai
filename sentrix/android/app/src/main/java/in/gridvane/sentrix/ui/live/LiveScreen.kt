package `in`.gridvane.sentrix.ui.live

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import `in`.gridvane.sentrix.data.api.Channel
import `in`.gridvane.sentrix.data.api.SentrixApi
import `in`.gridvane.sentrix.ui.theme.StateColors
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import javax.inject.Inject

data class LiveState(
    val loading: Boolean = true,
    val channels: List<Channel> = emptyList(),
    val gridSize: Int = 4,
    val dataSaver: Boolean = true,
    val error: String? = null,
)

@HiltViewModel
class LiveViewModel @Inject constructor(private val api: SentrixApi) : ViewModel() {
    private val _state = MutableStateFlow(LiveState())
    val state: StateFlow<LiveState> = _state.asStateFlow()

    init { load() }

    fun load() = viewModelScope.launch {
        runCatching { api.channels() }
            .onSuccess { p -> _state.update { it.copy(channels = p.data, loading = false) } }
            .onFailure { e ->
                _state.update {
                    it.copy(loading = false, error = e.message ?: "Could not load cameras.")
                }
            }
    }

    fun setGrid(n: Int) = _state.update { it.copy(gridSize = n) }
    fun toggleDataSaver() = _state.update { it.copy(dataSaver = !it.dataSaver) }
}

@Composable
fun LiveScreen(vm: LiveViewModel = hiltViewModel()) {
    val state by vm.state.collectAsStateWithLifecycle()

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            listOf(1, 4, 9, 16).forEach { n ->
                FilterChip(
                    selected = state.gridSize == n,
                    onClick = { vm.setGrid(n) },
                    label = { Text("$n") },
                    modifier = Modifier.padding(end = 6.dp),
                )
            }
            Spacer(Modifier.weight(1f))
            // Mobile data is expensive here; thumbnails by default is the
            // respectful default, not a hidden setting.
            FilterChip(
                selected = state.dataSaver,
                onClick = { vm.toggleDataSaver() },
                label = { Text("Data saver", fontSize = 12.sp) },
            )
        }

        if (state.dataSaver) {
            Text(
                "Showing still frames to save mobile data. Tap a camera for live video.",
                Modifier.padding(horizontal = 16.dp, vertical = 4.dp),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }

        val columns = when (state.gridSize) { 1 -> 1; 4 -> 2; 9 -> 3; else -> 4 }
        LazyVerticalGrid(
            columns = GridCells.Fixed(columns),
            modifier = Modifier.fillMaxSize().padding(horizontal = 12.dp),
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            items(state.channels.take(state.gridSize), key = { it.id }) { ch ->
                CameraTile(ch, state.dataSaver)
            }
        }
    }
}

@Composable
private fun CameraTile(channel: Channel, dataSaver: Boolean) {
    Card(Modifier.aspectRatio(16f / 9f)) {
        Box(Modifier.fillMaxSize().background(Color.Black)) {
            // Real decode attaches here via ExoPlayer (playback) or libwebrtc
            // (live). Max 4 concurrent decoders on low-end devices; beyond
            // that we fall back to periodic snapshots.
            Column(
                Modifier.align(Alignment.Center),
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(
                    if (dataSaver) "Still frame" else "Live",
                    fontSize = 11.sp,
                    color = if (dataSaver) StateColors.Offline else StateColors.Ok,
                )
            }
            Row(
                Modifier.align(Alignment.BottomStart).padding(8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    channel.displayName,
                    color = Color.White,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Medium,
                )
                if (channel.aiEnabled) {
                    Spacer(Modifier.width(6.dp))
                    Box(
                        Modifier.size(6.dp).clip(RoundedCornerShape(3.dp))
                            .background(StateColors.Ai)
                    )
                }
            }
            // A sub-stream below the detector minimum is worth flagging: it
            // is why distant objects get missed.
            channel.subStream?.let { s ->
                if (!s.meetsAiMinimum && channel.aiEnabled) {
                    Text(
                        "low-res",
                        Modifier.align(Alignment.TopEnd).padding(6.dp),
                        color = StateColors.Warn,
                        fontSize = 10.sp,
                    )
                }
            }
        }
    }
}
