@echo off
setlocal
pushd "%~dp0.." || exit /b 1
if not exist ".build-venv\Scripts\python.exe" (
    python -m venv .build-venv || goto failed
)
".build-venv\Scripts\python.exe" -m pip install --only-binary=:all: -r requirements-build.txt || goto failed
".build-venv\Scripts\python.exe" tools\build_portable.py || goto failed
echo Portable build ready in dist
popd
exit /b 0
:failed
echo Build failed. See messages above.
popd
exit /b 1
