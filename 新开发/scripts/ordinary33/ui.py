"""Copy the maintained web assets. Preview and production share the same application."""
from pathlib import Path
import shutil

WEB=Path(__file__).resolve().parents[2]/'apps/illustration-review'

def render(out):
    out.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(WEB/'preview.html',out/'index.html')
    for file in ('app.js','style.css','product_tools.js'):
        shutil.copyfile(WEB/file,out/file)
