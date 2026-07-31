# Kotlinx serialization
-keepattributes *Annotation*, InnerClasses
-dontnote kotlinx.serialization.**
-keepclassmembers class **$$serializer { *; }
-keepclasseswithmembers class * { @kotlinx.serialization.Serializable <fields>; }

# Retrofit
-keepattributes Signature, Exceptions
-keep,allowobfuscation interface <1>
-keepclasseswithmembers class * { @retrofit2.http.* <methods>; }

# Room
-keep class * extends androidx.room.RoomDatabase { <init>(); }

# Media3
-keep class androidx.media3.** { *; }
