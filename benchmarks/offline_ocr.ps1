# Synthetic acceptance fixtures only. Use the installed Windows OCR language pack.
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$TaskMethod = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetGenericArguments().Count -eq 1
} | Select-Object -First 1
function Wait-OcrOperation($operation, [Type]$resultType) {
    $task = $TaskMethod.MakeGenericMethod($resultType).Invoke($null,@($operation))
    $task.GetAwaiter().GetResult()
}
$Engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if (!$Engine) { throw "No local Windows OCR language pack." }
$Results = [ordered]@{}
foreach ($Name in @("fr_print","es_print","it_print","fr_script","it_multiple_records","fr_multiple_records")) {
    $Path = Join-Path $PSScriptRoot "fixtures\$Name.png"
    $File = Wait-OcrOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
    $Stream = Wait-OcrOperation ($File.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    try {
        $Decoder = Wait-OcrOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($Stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
        $Bitmap = Wait-OcrOperation ($Decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
        try {
            $Result = Wait-OcrOperation ($Engine.RecognizeAsync($Bitmap)) ([Windows.Media.Ocr.OcrResult])
            $Results[$Name] = @($Result.Lines | ForEach-Object { $_.Text })
        } finally { $Bitmap.Dispose() }
    } finally { $Stream.Dispose() }
}
$Results | ConvertTo-Json | Set-Content -Encoding UTF8 -LiteralPath (Join-Path $PSScriptRoot "..\storage\tmp_uploads\ocr.json")
