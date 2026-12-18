@echo off
set APP_HOME=%~dp0
if defined JAVA_HOME set PATH=%JAVA_HOME%\bin;%PATH%
java -classpath "%APP_HOME%gradle\wrapper\gradle-wrapper.jar" org.gradle.wrapper.GradleWrapperMain %*
