# Builds dist\ClickWeft.exe. Run from the repository root inside your virtual environment.
python assets/make_icon.py
pyinstaller --noconfirm --clean --onefile --windowed --name ClickWeft --icon assets/app_icon.ico --add-data "assets:assets" --collect-all customtkinter --collect-submodules winrt --hidden-import pynput.mouse._win32 --hidden-import pynput.keyboard._win32 main.py
