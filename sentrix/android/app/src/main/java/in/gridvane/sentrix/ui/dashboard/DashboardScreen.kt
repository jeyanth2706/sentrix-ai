package `in`.gridvane.sentrix.ui.dashboard

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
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
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import `in`.gridvane.sentrix.data.api.AttentionItem
import `in`.gridvane.sentrix.ui.theme.StateColors

/**
 * Home.
 *
 * Answer before interface: the estate's condition is stated in one sentence,
 * in the largest type on screen, before any control is shown. And when
 * nothing is wrong we say so explicitly — ambiguous silence is what makes
 * people stop trusting a security product.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun DashboardScreen(
    onDiagnose: (String) -> Unit,
    onOpenSite: (String) -> Unit,
    vm: DashboardViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsStateWithLifecycle()

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("SentriX AI", fontWeight = FontWeight.SemiBold) },
                actions = {
                    if (state.offline) {
                        AssistChip(
                            onClick = { vm.refresh() },
                            label = { Text("Offline · tap to retry", fontSize = 12.sp) },
                        )
                    }
                },
            )
        },
    ) { padding ->
        LazyColumn(
            modifier = Modifier.fillMaxSize().padding(padding).padding(horizontal = 16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            item { Spacer(Modifier.height(4.dp)) }

            item {
                state.brief?.let { brief ->
                    HeadlineCard(
                        headline = brief.headline,
                        offlineCount = brief.devicesOffline,
                        criticalCount = brief.criticalEvents,
                        predictions = brief.predictionsOpen,
                        reassurance = brief.reassurance,
                    )
                } ?: if (state.loading) LoadingCard() else Unit
            }

            val items = state.brief?.attentionItems.orEmpty()
            if (items.isNotEmpty()) {
                item {
                    Text(
                        "Needs attention",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                }
                items(items) { item -> AttentionCard(item, onDiagnose) }
            }

            if (state.sites.isNotEmpty()) {
                item {
                    Text(
                        "Sites",
                        style = MaterialTheme.typography.labelLarge,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(top = 8.dp),
                    )
                }
                items(state.sites) { site ->
                    SiteCard(
                        name = site.name,
                        score = site.healthScore,
                        grade = site.grade,
                        cameras = site.channelsConnected,
                        aiCameras = site.channelsAi,
                        onClick = { onOpenSite(site.id) },
                    )
                }
            }

            item { Spacer(Modifier.height(24.dp)) }
        }
    }
}

@Composable
private fun HeadlineCard(
    headline: String,
    offlineCount: Int,
    criticalCount: Int,
    predictions: Int,
    reassurance: String?,
) {
    val tone = when {
        offlineCount > 0 || criticalCount > 0 -> StateColors.Error
        predictions > 0 -> StateColors.Warn
        else -> StateColors.Ok
    }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(20.dp)) {
            Text(
                headline,
                fontSize = 26.sp,
                lineHeight = 34.sp,
                fontWeight = FontWeight.SemiBold,
                color = tone,
            )
            Spacer(Modifier.height(12.dp))
            Row(horizontalArrangement = Arrangement.spacedBy(20.dp)) {
                Metric("Offline", offlineCount)
                Metric("Critical", criticalCount)
                Metric("Predicted", predictions)
            }
            reassurance?.let {
                Spacer(Modifier.height(14.dp))
                // AI-generated text is always marked, everywhere, in purple.
                Row {
                    Box(
                        Modifier.width(3.dp).height(38.dp)
                            .clip(RoundedCornerShape(2.dp))
                            .background(StateColors.Ai)
                    )
                    Spacer(Modifier.width(10.dp))
                    Text(
                        it,
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                }
            }
        }
    }
}

@Composable
private fun Metric(label: String, value: Int) {
    Column {
        Text(
            label.uppercase(),
            fontSize = 10.sp,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
        )
        Text("$value", fontSize = 20.sp, fontWeight = FontWeight.Medium)
    }
}

@Composable
private fun AttentionCard(item: AttentionItem, onDiagnose: (String) -> Unit) {
    Card(Modifier.fillMaxWidth()) {
        Row(
            Modifier.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.width(4.dp).height(48.dp)
                    .clip(RoundedCornerShape(2.dp))
                    .background(
                        if (item.severity == "high") StateColors.Error else StateColors.Warn
                    )
            )
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text(item.title, fontWeight = FontWeight.Medium)
                Text(
                    item.detail,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
            item.deviceId?.let { id ->
                // 48dp minimum touch target — this audience is not all 25.
                TextButton(onClick = { onDiagnose(id) }, modifier = Modifier.heightIn(min = 48.dp)) {
                    Text("Diagnose")
                }
            }
        }
    }
}

@Composable
private fun SiteCard(
    name: String, score: Int?, grade: String?,
    cameras: Int, aiCameras: Int, onClick: () -> Unit,
) {
    Card(Modifier.fillMaxWidth(), onClick = onClick) {
        Row(
            Modifier.padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Text(name, fontWeight = FontWeight.Medium)
                Row {
                    Text(
                        "$cameras cameras · ",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Text(
                        "$aiCameras with AI",
                        style = MaterialTheme.typography.bodySmall,
                        color = StateColors.Ai,
                    )
                }
            }
            score?.let {
                Text(
                    "$it",
                    fontSize = 22.sp,
                    fontWeight = FontWeight.SemiBold,
                    color = StateColors.forGrade(grade),
                )
            }
        }
    }
}

@Composable
private fun LoadingCard() {
    // Skeleton, never a spinner: a shaped placeholder reads as "loading",
    // a spinner reads as "stuck".
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(20.dp)) {
            Box(Modifier.fillMaxWidth(0.7f).height(28.dp)
                .clip(RoundedCornerShape(6.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant))
            Spacer(Modifier.height(12.dp))
            Box(Modifier.fillMaxWidth(0.4f).height(16.dp)
                .clip(RoundedCornerShape(6.dp))
                .background(MaterialTheme.colorScheme.surfaceVariant))
        }
    }
}
