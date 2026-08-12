package `in`.gridvane.sentrix.ui.incidents

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import `in`.gridvane.sentrix.data.api.Notification
import `in`.gridvane.sentrix.ui.theme.StateColors

/**
 * Notification inbox.
 *
 * Undelivered alerts are called out at the top. An operator who thinks their
 * team was paged, when in fact nothing left the server, is the single most
 * dangerous state this product can be in.
 */
@Composable
fun NotificationsScreen(
    onOpenIncident: (String) -> Unit,
    vm: NotificationsViewModel = hiltViewModel(),
) {
    val state by vm.state.collectAsStateWithLifecycle()
    val undelivered = state.notifications.count {
        it.status == "provider_not_configured" || it.status == "failed"
    }

    Column(Modifier.fillMaxSize()) {
        Row(
            Modifier.fillMaxWidth().padding(16.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
        ) {
            FilterChip(
                selected = state.unreadOnly,
                onClick = { vm.setUnreadOnly(!state.unreadOnly) },
                label = { Text("Unread only") },
            )
            Spacer(Modifier.weight(1f))
            if (state.unread > 0) {
                TextButton(onClick = vm::markAllRead) { Text("Mark all read") }
            }
        }

        if (undelivered > 0) {
            Card(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                colors = CardDefaults.cardColors(
                    containerColor = StateColors.Warn.copy(alpha = 0.12f),
                ),
            ) {
                Text(
                    "$undelivered alert" + (if (undelivered == 1) "" else "s") +
                        " never left the server. Ask your administrator to configure " +
                        "push, SMS or email delivery.",
                    Modifier.padding(16.dp),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Spacer(Modifier.height(8.dp))
        }

        state.error?.let { message ->
            Card(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp),
                colors = CardDefaults.cardColors(
                    containerColor = StateColors.Error.copy(alpha = 0.12f),
                ),
            ) {
                Column(Modifier.padding(16.dp)) {
                    Text(message, style = MaterialTheme.typography.bodySmall)
                    Spacer(Modifier.height(8.dp))
                    OutlinedButton(onClick = vm::refresh) { Text("Retry") }
                }
            }
        }

        when {
            state.loading && state.notifications.isEmpty() -> {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    CircularProgressIndicator()
                }
            }
            state.notifications.isEmpty() && state.error == null -> {
                Box(Modifier.fillMaxSize().padding(32.dp), contentAlignment = Alignment.Center) {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(
                            if (state.unreadOnly) "Nothing unread" else "No notifications",
                            style = MaterialTheme.typography.headlineSmall,
                            color = StateColors.Ok,
                        )
                        Spacer(Modifier.height(8.dp))
                        Text(
                            "Your cameras are being watched.",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                }
            }
            else -> {
                LazyColumn(
                    Modifier.fillMaxSize().padding(horizontal = 16.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    items(state.notifications, key = { it.id }) { n ->
                        NotificationCard(
                            n,
                            onOpen = { n.incidentId?.let(onOpenIncident) },
                            onMarkRead = { vm.markRead(n.id) },
                        )
                    }
                    item { Spacer(Modifier.height(16.dp)) }
                }
            }
        }
    }
}

@Composable
private fun NotificationCard(n: Notification, onOpen: () -> Unit, onMarkRead: () -> Unit) {
    Card(Modifier.fillMaxWidth().clickable(enabled = n.incidentId != null, onClick = onOpen)) {
        Column(Modifier.padding(16.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(
                    Modifier.size(8.dp).clip(CircleShape).background(severityColour(n.severity))
                )
                Spacer(Modifier.width(8.dp))
                Text(n.title, fontWeight = FontWeight.Medium, modifier = Modifier.weight(1f))
                if (n.readAt == null) {
                    Box(Modifier.size(8.dp).clip(CircleShape).background(StateColors.Ai))
                }
            }
            n.body?.let {
                Spacer(Modifier.height(6.dp))
                Text(it, style = MaterialTheme.typography.bodyMedium)
            }
            Spacer(Modifier.height(10.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(
                    deliveryLabel(n.status) +
                        (n.failedReason?.let { " — $it" } ?: ""),
                    fontSize = 11.sp,
                    color = when (n.status) {
                        "delivered", "sent" -> StateColors.Ok
                        "queued" -> MaterialTheme.colorScheme.onSurfaceVariant
                        else -> StateColors.Warn
                    },
                )
                Spacer(Modifier.weight(1f))
                if (n.readAt == null) {
                    TextButton(onClick = onMarkRead) { Text("Mark read") }
                }
            }
        }
    }
}
