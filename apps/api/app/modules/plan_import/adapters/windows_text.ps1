param([string]$Picture,[string]$Out)
# Reads the texts on a picture with the reader built into Windows (free, on this computer).
# Called by plan_text.py; writes one JSON row per line of text and language.
[Console]::OutputEncoding=[Text.Encoding]::UTF8
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics,ContentType=WindowsRuntime]
[void][Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
[void][Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$asTask=([System.WindowsRuntimeSystemExtensions].GetMethods()|Where-Object{$_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'})[0]
function Wait-Op($op,$type){$t=$asTask.MakeGenericMethod($type).Invoke($null,@($op));[void]$t.Wait(-1);$t.Result}
$all=@()
 $file=Wait-Op ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Picture)) ([Windows.Storage.StorageFile])
 $s=Wait-Op ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
 $d=Wait-Op ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($s)) ([Windows.Graphics.Imaging.BitmapDecoder])
 $b=Wait-Op ($d.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
 foreach($l in 'en-US','ru'){
  $e=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage((New-Object Windows.Globalization.Language $l))
  if($null -eq $e){continue}
  $r=Wait-Op ($e.RecognizeAsync($b)) ([Windows.Media.Ocr.OcrResult])
  foreach($line in $r.Lines){ $w=$line.Words; $x0=($w|ForEach-Object{$_.BoundingRect.X}|Measure-Object -Minimum).Minimum;$y0=($w|ForEach-Object{$_.BoundingRect.Y}|Measure-Object -Minimum).Minimum;$x1=($w|ForEach-Object{$_.BoundingRect.X+$_.BoundingRect.Width}|Measure-Object -Maximum).Maximum;$y1=($w|ForEach-Object{$_.BoundingRect.Y+$_.BoundingRect.Height}|Measure-Object -Maximum).Maximum
   $all+=[pscustomobject]@{lang=$l;text=$line.Text;box=@([int]$x0,[int]$y0,[int]$x1,[int]$y1);w=[int]$b.PixelWidth;h=[int]$b.PixelHeight} } }
 $s.Dispose()
[IO.File]::WriteAllText($Out,(ConvertTo-Json @($all) -Depth 4 -Compress),(New-Object Text.UTF8Encoding $false))
