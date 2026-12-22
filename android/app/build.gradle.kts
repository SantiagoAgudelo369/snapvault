plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
}

// Optional release signing. Set all of these environment variables to sign the release build:
//   SNAPVAULT_KEYSTORE            path to the keystore file
//   SNAPVAULT_KEYSTORE_PASSWORD   keystore password
//   SNAPVAULT_KEY_ALIAS           key alias
//   SNAPVAULT_KEY_PASSWORD        key password (defaults to the keystore password)
// Without them the release build is left unsigned.
val keystorePath: String? = System.getenv("SNAPVAULT_KEYSTORE")?.takeIf { it.isNotBlank() }
val keystorePassword: String? = System.getenv("SNAPVAULT_KEYSTORE_PASSWORD")
val keyAliasName: String? = System.getenv("SNAPVAULT_KEY_ALIAS")
val keyPasswordValue: String? = System.getenv("SNAPVAULT_KEY_PASSWORD") ?: keystorePassword
val signRelease = keystorePath != null && file(keystorePath).isFile &&
    !keystorePassword.isNullOrEmpty() && !keyAliasName.isNullOrEmpty()

android {
    namespace = "com.ironcoreapps.snapvault"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.ironcoreapps.snapvault"
        minSdk = 26
        targetSdk = 36
        versionCode = 3
        versionName = "0.3.0"
    }

    if (signRelease) {
        signingConfigs {
            create("release") {
                storeFile = file(keystorePath!!)
                storePassword = keystorePassword
                keyAlias = keyAliasName
                keyPassword = keyPasswordValue
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = true
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (signRelease) signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures { compose = true }
    lint { abortOnError = false }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.compose.ui)
    implementation(libs.androidx.compose.ui.graphics)
    implementation(libs.androidx.compose.ui.tooling.preview)
    implementation(libs.androidx.compose.material3)
    implementation(libs.androidx.compose.material.icons.extended)
    debugImplementation(libs.androidx.compose.ui.tooling)

    testImplementation(libs.junit)

    // Upload (OkHttp), background queue (WorkManager), image/video shrinking (Media3).
    implementation(libs.okhttp)
    implementation(libs.androidx.work.runtime.ktx)
    implementation(libs.androidx.media3.common)
    implementation(libs.androidx.media3.transformer)
    implementation(libs.androidx.media3.effect)
}
