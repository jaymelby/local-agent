from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

_PS_OCR_SCRIPT = r"""
param([Parameter(Mandatory=$true)][string]$PathsJsonFile)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Storage.FileAccessMode, Windows.Storage, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType=WindowsRuntime]

$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
})[0]

function Await-WinRT($WinRtTask, $ResultType) {
    $netTask = $asTaskGeneric.MakeGenericMethod($ResultType).Invoke($null, @($WinRtTask))
    $netTask.Wait(-1) | Out-Null
    return $netTask.Result
}

$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $engine) {
    throw 'Windows OCR engine is unavailable for user profile languages.'
}

$paths = Get-Content -LiteralPath $PathsJsonFile -Raw -Encoding UTF8 | ConvertFrom-Json
if ($paths -is [string]) { $paths = @($paths) }

$outputs = @()
foreach ($p in $paths) {
    $file = Await-WinRT ([Windows.Storage.StorageFile]::GetFileFromPathAsync($p)) ([Windows.Storage.StorageFile])
    $stream = Await-WinRT ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $decoder = Await-WinRT ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $bitmap = Await-WinRT ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        $result = Await-WinRT ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = @()
        foreach ($line in $result.Lines) {
            if ($line.Text) { $lines += $line.Text }
        }
        $outputs += ($lines -join "`n")
    } finally {
        if ($stream) { $stream.Dispose() }
    }
}

$json = ConvertTo-Json -InputObject $outputs -Compress
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
[Console]::WriteLine($json)
"""


def ocr_image_files(image_paths: list[Path], *, timeout_s: int = 90) -> list[str]:
    """Run Windows built-in offline WinRT OCR over a batch of image files in one call."""
    if not image_paths:
        return []
    if sys.platform != "win32":
        raise RuntimeError("Built-in Windows OCR is only available on Windows.")

    with tempfile.TemporaryDirectory(prefix="local_agent_ocr_") as tmp:
        tmp_dir = Path(tmp)
        script_file = tmp_dir / "run_ocr.ps1"
        paths_file = tmp_dir / "paths.json"
        script_file.write_text(_PS_OCR_SCRIPT, encoding="utf-8")

        # Normalize images that Windows BitmapDecoder might reject (e.g. WEBP) to temp PNGs
        resolved_paths: list[str] = []
        for idx, p in enumerate(image_paths):
            abs_p = p.resolve()
            if abs_p.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}:
                resolved_paths.append(str(abs_p))
            else:
                from PIL import Image

                out_png = tmp_dir / f"img_{idx}.png"
                with Image.open(abs_p) as im:
                    im.convert("RGB").save(out_png, format="PNG")
                resolved_paths.append(str(out_png))

        paths_file.write_text(json.dumps(resolved_paths), encoding="utf-8")
        proc = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_file),
                "-PathsJsonFile",
                str(paths_file),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or f"Windows OCR failed (exit {proc.returncode}).")
        raw = proc.stdout.strip()
        if not raw:
            return [""] * len(image_paths)
        parsed = json.loads(raw)
        if isinstance(parsed, str):
            return [parsed]
        return [str(x) for x in parsed]


def ocr_pdf_pages(
    pdf_path: Path,
    page_indices: list[int],
    *,
    scale: float = 2.0,
    timeout_s: int = 120,
) -> dict[int, str]:
    """Render selected 0-based PDF pages via pypdfium2 and run batched Windows offline OCR."""
    if not page_indices:
        return {}
    import pypdfium2 as pdfium

    with tempfile.TemporaryDirectory(prefix="local_agent_pdf_ocr_") as tmp:
        tmp_dir = Path(tmp)
        rendered_paths: list[Path] = []
        valid_indices: list[int] = []
        doc = pdfium.PdfDocument(str(pdf_path))
        try:
            total = len(doc)
            for idx in page_indices:
                if idx < 0 or idx >= total:
                    continue
                page = doc[idx]
                try:
                    bitmap = page.render(scale=scale)
                    pil_img = bitmap.to_pil()
                    out_png = tmp_dir / f"page_{idx:04d}.png"
                    pil_img.save(out_png, format="PNG")
                    rendered_paths.append(out_png)
                    valid_indices.append(idx)
                finally:
                    page.close()
        finally:
            doc.close()

        if not rendered_paths:
            return {}
        texts = ocr_image_files(rendered_paths, timeout_s=timeout_s)
        return {idx: txt for idx, txt in zip(valid_indices, texts)}
