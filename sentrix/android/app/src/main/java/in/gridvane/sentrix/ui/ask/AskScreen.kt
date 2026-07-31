package `in`.gridvane.sentrix.ui.ask

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import `in`.gridvane.sentrix.ui.theme.StateColors

private val EXAMPLES = listOf(
    "இன்று வந்தவர்களை காட்டு",
    "show everyone wearing a red shirt today",
    "कल रात गेट पर कौन आया",
    "why is the rear gate camera offline?",
)

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AskScreen(vm: AskViewModel = hiltViewModel()) {
    val state by vm.state.collectAsStateWithLifecycle()

    Column(Modifier.fillMaxSize().padding(16.dp)) {
        OutlinedTextField(
            value = state.query,
            onValueChange = vm::onQueryChange,
            modifier = Modifier.fillMaxWidth(),
            placeholder = { Text("Ask anything about your cameras") },
            minLines = 2,
        )
        Spacer(Modifier.height(8.dp))
        Button(
            onClick = { vm.ask() },
            enabled = !state.busy && state.query.isNotBlank(),
            modifier = Modifier.fillMaxWidth().heightIn(min = 48.dp),
        ) { Text(if (state.busy) "Thinking…" else "Ask") }

        Spacer(Modifier.height(16.dp))

        LazyColumn(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            if (state.result == null && !state.busy) {
                items(EXAMPLES) { example ->
                    Card(
                        Modifier.fillMaxWidth(),
                        onClick = { vm.ask(example) },
                    ) {
                        Text(
                            example,
                            Modifier.padding(14.dp),
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }

            when (val r = state.result) {
                is AskResult.Operational -> {
                    item { AiAnswer(r.response.message) }
                    if (r.response.citations.isNotEmpty()) {
                        item {
                            Text(
                                "Based on: " + r.response.citations.joinToString { it.label },
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                        }
                    }
                }

                is AskResult.Footage -> {
                    item {
                        Card(Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(14.dp)) {
                                Text(
                                    "UNDERSTOOD AS",
                                    fontSize = 10.sp,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Text(r.response.interpretation.textEn)
                                Text(
                                    "${r.response.total} match(es) · ${r.response.tookMs} ms",
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                    // Saying what could NOT be evaluated is what earns the
                    // right to be imperfect.
                    items(r.response.caveats) { caveat -> CaveatCard(caveat) }
                    items(r.response.results) { hit ->
                        Card(Modifier.fillMaxWidth()) {
                            Column(Modifier.padding(14.dp)) {
                                Text(
                                    hit.channelName ?: "Camera",
                                    fontWeight = FontWeight.Medium,
                                )
                                Text(
                                    hit.matchedOn.joinToString(" · "),
                                    style = MaterialTheme.typography.bodySmall,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                            }
                        }
                    }
                }

                is AskResult.Failed -> item {
                    Card(Modifier.fillMaxWidth()) {
                        Text(
                            r.message,
                            Modifier.padding(14.dp),
                            color = StateColors.Error,
                        )
                    }
                }

                null -> Unit
            }
        }
    }
}

/** AI-generated text is always marked, everywhere, in purple. */
@Composable
private fun AiAnswer(text: String) {
    Row(Modifier.fillMaxWidth()) {
        Box(
            Modifier.width(3.dp).fillMaxHeight().heightIn(min = 40.dp)
                .clip(RoundedCornerShape(2.dp))
                .background(StateColors.Ai)
        )
        Spacer(Modifier.width(12.dp))
        Text(text, style = MaterialTheme.typography.bodyMedium)
    }
}

@Composable
private fun CaveatCard(text: String) {
    Card(
        Modifier.fillMaxWidth(),
        colors = CardDefaults.cardColors(
            containerColor = StateColors.Warn.copy(alpha = 0.12f)
        ),
    ) {
        Text(
            "ℹ $text",
            Modifier.padding(14.dp),
            style = MaterialTheme.typography.bodySmall,
            color = StateColors.Warn,
        )
    }
}
