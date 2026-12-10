"""Use Playwright's versioned Chromium; allow an explicitly selected local binary."""
import os
from pathlib import Path


def launch_browser(playwright):
    executable=os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE')
    if executable and not Path(executable).is_file():
        raise RuntimeError('PLAYWRIGHT_CHROMIUM_EXECUTABLE does not point to a browser file')
    return playwright.chromium.launch(headless=True,**({'executable_path':executable} if executable else {}))
