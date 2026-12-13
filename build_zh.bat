@echo off
python "%~dp0localization\build_zh.py" %*
exit /b %errorlevel%
