package `in`.gridvane.sentrix

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Home
import androidx.compose.material.icons.filled.MoreHoriz
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.QuestionAnswer
import androidx.compose.material.icons.filled.Videocam
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Tab
import androidx.compose.material3.TabRow
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.compose.ui.res.stringResource
import androidx.navigation.NavDestination.Companion.hierarchy
import androidx.navigation.NavGraph.Companion.findStartDestination
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.currentBackStackEntryAsState
import androidx.navigation.compose.rememberNavController
import dagger.hilt.android.AndroidEntryPoint
import `in`.gridvane.sentrix.ui.alerts.AlertsScreen
import `in`.gridvane.sentrix.ui.ask.AskScreen
import `in`.gridvane.sentrix.ui.dashboard.DashboardScreen
import `in`.gridvane.sentrix.ui.incidents.IncidentDetailScreen
import `in`.gridvane.sentrix.ui.incidents.IncidentsScreen
import `in`.gridvane.sentrix.ui.incidents.NotificationsScreen
import `in`.gridvane.sentrix.ui.live.LiveScreen
import `in`.gridvane.sentrix.ui.theme.SentrixTheme

@AndroidEntryPoint
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        setContent { SentrixTheme { SentrixApp() } }
    }
}

/**
 * Five destinations, no more.
 *
 * Home answers "is everything alright?" before offering any control. Search
 * and Copilot share one destination because users do not distinguish between
 * "show me the delivery guy" and "why is camera 7 down".
 */
private enum class Destination(
    val route: String,
    val labelRes: Int,
    val icon: ImageVector,
) {
    HOME("home", R.string.nav_home, Icons.Filled.Home),
    LIVE("live", R.string.nav_live, Icons.Filled.Videocam),
    ALERTS("alerts", R.string.nav_alerts, Icons.Filled.Notifications),
    ASK("ask", R.string.nav_ask, Icons.Filled.QuestionAnswer),
    MORE("more", R.string.nav_more, Icons.Filled.MoreHoriz),
}

@Composable
fun SentrixApp() {
    val nav = rememberNavController()
    val backStack by nav.currentBackStackEntryAsState()
    val current = backStack?.destination

    Scaffold(
        bottomBar = {
            NavigationBar {
                Destination.entries.forEach { dest ->
                    val selected =
                        current?.hierarchy?.any { it.route == dest.route } == true
                    NavigationBarItem(
                        selected = selected,
                        onClick = {
                            nav.navigate(dest.route) {
                                // Single top-level back stack: tabs should not
                                // pile up history the way a phone's back button
                                // makes users expect an exit.
                                popUpTo(nav.graph.findStartDestination().id) {
                                    saveState = true
                                }
                                launchSingleTop = true
                                restoreState = true
                            }
                        },
                        icon = {
                            Icon(dest.icon, contentDescription = stringResource(dest.labelRes))
                        },
                        label = { Text(stringResource(dest.labelRes)) },
                    )
                }
            }
        },
    ) { padding ->
        NavHost(
            navController = nav,
            startDestination = Destination.HOME.route,
            modifier = Modifier.padding(padding),
        ) {
            composable(Destination.HOME.route) {
                DashboardScreen(
                    onDiagnose = { deviceId -> nav.navigate("diagnose/$deviceId") },
                    onOpenSite = { siteId -> nav.navigate("site/$siteId") },
                )
            }
            composable(Destination.LIVE.route) { LiveScreen() }
            composable(Destination.ALERTS.route) {
                AlertsHub(onOpenIncident = { id -> nav.navigate("incident/$id") })
            }
            composable(Destination.ASK.route) { AskScreen() }
            composable(Destination.MORE.route) { MoreScreen() }

            // Deep links from push notifications land here directly, so a
            // tap on an alert opens the clip rather than the home screen.
            composable("diagnose/{deviceId}") { AlertsScreen() }
            composable("site/{siteId}") { LiveScreen() }
            composable("incident/{incidentId}") { entry ->
                val id = entry.arguments?.getString("incidentId").orEmpty()
                IncidentDetailScreen(incidentId = id, onBack = { nav.popBackStack() })
            }
        }
    }
}

/**
 * The Alerts tab holds three related things a guard treats as one job: the
 * incidents that need a decision, the raw detections behind them, and the
 * inbox proving who was actually told.
 */
@Composable
private fun AlertsHub(onOpenIncident: (String) -> Unit) {
    var tab by remember { mutableIntStateOf(0) }
    val titles = listOf("Incidents", "Inbox", "Detections")

    Column(Modifier.fillMaxWidth()) {
        TabRow(selectedTabIndex = tab) {
            titles.forEachIndexed { index, title ->
                Tab(
                    selected = tab == index,
                    onClick = { tab = index },
                    text = { Text(title) },
                )
            }
        }
        when (tab) {
            0 -> IncidentsScreen(onOpen = onOpenIncident)
            1 -> NotificationsScreen(onOpenIncident = onOpenIncident)
            else -> AlertsScreen()
        }
    }
}

@Composable
private fun MoreScreen() {
    Column(Modifier.padding(24.dp)) {
        Text("Sites, users, compliance, billing and settings live here.")
    }
}
