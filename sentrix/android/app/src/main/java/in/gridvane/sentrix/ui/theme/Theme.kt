package `in`.gridvane.sentrix.ui.theme

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext

/** Semantic colours. Status is never conveyed by colour alone — every use
 *  is paired with an icon and a text label for accessibility. */
object StateColors {
    val Ok      = Color(0xFF10B981)
    val Warn    = Color(0xFFF59E0B)
    val Error   = Color(0xFFEF4444)
    val Crit    = Color(0xFFDC2626)
    val Offline = Color(0xFF6B7280)
    /** Everything AI-generated is marked with this, consistently. */
    val Ai      = Color(0xFF8B5CF6)

    fun forGrade(grade: String?): Color = when (grade) {
        "A" -> Ok
        "B" -> Color(0xFF0EA5E9)
        "C" -> Warn
        "D" -> Error
        "F" -> Crit
        else -> Offline
    }
}

private val DarkColors = darkColorScheme(
    primary = Color(0xFF0EA5E9),
    onPrimary = Color.White,
    secondary = Color(0xFFF59E0B),      // saffron accent, used sparingly
    background = Color(0xFF0B0E14),
    surface = Color(0xFF141922),
    surfaceVariant = Color(0xFF1C2230),
    onBackground = Color(0xFFE8EDF5),
    onSurface = Color(0xFFE8EDF5),
    onSurfaceVariant = Color(0xFF94A3B8),
    error = Color(0xFFEF4444),
)

// Light is a full first-class variant, not an afterthought: Indian shop
// floors are bright and many users will never enable dark mode.
private val LightColors = lightColorScheme(
    primary = Color(0xFF0369A1),
    onPrimary = Color.White,
    secondary = Color(0xFFB45309),
    background = Color(0xFFF8FAFC),
    surface = Color.White,
    surfaceVariant = Color(0xFFF1F5F9),
    onBackground = Color(0xFF0F172A),
    onSurface = Color(0xFF0F172A),
    onSurfaceVariant = Color(0xFF475569),
    error = Color(0xFFDC2626),
)

@Composable
fun SentrixTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    dynamicColor: Boolean = false,
    content: @Composable () -> Unit,
) {
    val colors = when {
        dynamicColor && Build.VERSION.SDK_INT >= Build.VERSION_CODES.S -> {
            val ctx = LocalContext.current
            if (darkTheme) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
        }
        darkTheme -> DarkColors
        else -> LightColors
    }
    MaterialTheme(colorScheme = colors, typography = SentrixTypography, content = content)
}
