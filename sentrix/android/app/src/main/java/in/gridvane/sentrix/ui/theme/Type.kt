package `in`.gridvane.sentrix.ui.theme

import androidx.compose.material3.Typography
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/**
 * Body text starts at 15sp, not 14sp — this audience is not all twenty-five,
 * and the app is read on a bright shop floor.
 *
 * Line heights are generous because Tamil, Devanagari, Telugu, Kannada,
 * Malayalam and Bengali conjuncts need vertical room. Tamil strings also run
 * roughly 15% longer than English, so every layout is tested against the
 * longest supported string rather than the English one.
 */
val SentrixTypography = Typography(
    displayLarge  = TextStyle(fontSize = 40.sp, lineHeight = 50.sp, fontWeight = FontWeight.SemiBold),
    headlineLarge = TextStyle(fontSize = 30.sp, lineHeight = 40.sp, fontWeight = FontWeight.SemiBold),
    headlineSmall = TextStyle(fontSize = 22.sp, lineHeight = 32.sp, fontWeight = FontWeight.Medium),
    titleLarge    = TextStyle(fontSize = 20.sp, lineHeight = 30.sp, fontWeight = FontWeight.Medium),
    bodyLarge     = TextStyle(fontSize = 17.sp, lineHeight = 27.sp),
    bodyMedium    = TextStyle(fontSize = 15.sp, lineHeight = 25.sp),
    bodySmall     = TextStyle(fontSize = 13.sp, lineHeight = 21.sp),
    labelLarge    = TextStyle(fontSize = 13.sp, lineHeight = 18.sp, fontWeight = FontWeight.Medium),
    labelSmall    = TextStyle(fontSize = 11.sp, lineHeight = 16.sp),
)
