plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

android {
    namespace = "com.orotradewidget"
    compileSdk = 35
    buildFeatures { buildConfig = true }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    kotlinOptions { jvmTarget = "17" }

    defaultConfig {
        applicationId = "com.orotradewidget"
        minSdk = 26
        targetSdk = 34
        versionCode = 25
        versionName = "0.4.18"
    }
}

dependencies {
    implementation("androidx.core:core:1.13.0")
    implementation("com.squareup.okhttp3:okhttp:4.12.0")
}
