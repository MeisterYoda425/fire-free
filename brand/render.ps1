# Renders the Fire Free logo (brand\fire-free-logo.svg, drawn here again with GDI+) into the app's PNGs:
# launcher icon 96 px (xhdpi) and 192 px (xxxhdpi), TV banner 320x180 (xhdpi) and 640x360 (xxxhdpi).
Add-Type -AssemblyName System.Drawing
$res = Join-Path $PSScriptRoot "..\launcher\res"
$white = [System.Drawing.Color]::FromArgb(255, 0xf4, 0xf4, 0xf6)
$ember = [System.Drawing.Color]::FromArgb(255, 0xff, 0x6a, 0x2b)
$ink   = [System.Drawing.Color]::FromArgb(255, 0x0b, 0x0b, 0x0d)

function New-Canvas($w, $h) {
    $b = New-Object System.Drawing.Bitmap $w, $h
    $g = [System.Drawing.Graphics]::FromImage($b)
    $g.SmoothingMode = 'AntiAlias'; $g.PixelOffsetMode = 'HighQuality'; $g.TextRenderingHint = 'AntiAliasGridFit'
    return @($b, $g)
}

function Rounded($x, $y, $w, $h, $r) {
    $p = New-Object System.Drawing.Drawing2D.GraphicsPath
    $d = 2 * $r
    $p.AddArc($x, $y, $d, $d, 180, 90); $p.AddArc($x + $w - $d, $y, $d, $d, 270, 90)
    $p.AddArc($x + $w - $d, $y + $h - $d, $d, $d, 0, 90); $p.AddArc($x, $y + $h - $d, $d, $d, 90, 90)
    $p.CloseFigure(); return $p
}

# the mark in the 180x180 logo space, scaled by $s and moved by ($ox, $oy)
function Draw-Mark($g, $s, $ox, $oy) {
    $pt = { param($x, $y) New-Object System.Drawing.PointF ($ox + $x * $s), ($oy + $y * $s) }
    $tri = New-Object System.Drawing.Drawing2D.GraphicsPath
    $tri.AddPolygon([System.Drawing.PointF[]]@((& $pt 50 38), (& $pt 138 90), (& $pt 50 142)))
    $pen = New-Object System.Drawing.Pen $white, (10 * $s)
    $pen.LineJoin = 'Round'
    $g.FillPath((New-Object System.Drawing.SolidBrush $white), $tri)
    $g.DrawPath($pen, $tri)
    $fl = New-Object System.Drawing.Drawing2D.GraphicsPath
    $fl.AddBezier((& $pt 76 110), (& $pt 68 96), (& $pt 80 86), (& $pt 84 72))
    $fl.AddBezier((& $pt 84 72), (& $pt 92 84), (& $pt 102 92), (& $pt 98 110))
    $fl.AddBezier((& $pt 98 110), (& $pt 95 122), (& $pt 80 122), (& $pt 76 110))
    $fl.CloseFigure()
    $g.FillPath((New-Object System.Drawing.SolidBrush $ember), $fl)
}

function Save-Icon($size, $dir) {
    $b, $g = New-Canvas $size $size
    $g.Clear([System.Drawing.Color]::Transparent)
    $g.FillPath((New-Object System.Drawing.SolidBrush $ink), (Rounded 0 0 ($size - 1) ($size - 1) (22 * $size / 180)))
    Draw-Mark $g ($size / 180) 0 0
    New-Item -ItemType Directory -Force "$res\$dir" | Out-Null
    $b.Save("$res\$dir\ic_launcher.png", [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $b.Dispose()
}

function Save-Banner($w, $h, $dir) {
    $b, $g = New-Canvas $w $h
    $g.Clear($ink)
    $s = $h / 180 * .78                       # mark fills ~78 % of the banner height
    Draw-Mark $g $s ($w * .06) (($h - 180 * $s) / 2)
    $font = New-Object System.Drawing.Font "Segoe UI Semibold", ($h * .19), ([System.Drawing.FontStyle]::Regular), ([System.Drawing.GraphicsUnit]::Pixel)
    $fmt = New-Object System.Drawing.StringFormat; $fmt.LineAlignment = 'Center'
    $g.DrawString("Fire Free", $font, (New-Object System.Drawing.SolidBrush $white), (New-Object System.Drawing.RectangleF ($w * .43), 0, ($w * .57), $h), $fmt)
    New-Item -ItemType Directory -Force "$res\$dir" | Out-Null
    $b.Save("$res\$dir\banner.png", [System.Drawing.Imaging.ImageFormat]::Png); $g.Dispose(); $b.Dispose()
}

Save-Icon 96 "drawable-xhdpi"; Save-Icon 192 "drawable-xxxhdpi"
Save-Banner 320 180 "drawable-xhdpi"; Save-Banner 640 360 "drawable-xxxhdpi"
# a large preview for the brain / documents
$b, $g = New-Canvas 512 512; $g.Clear([System.Drawing.Color]::Transparent)
$g.FillPath((New-Object System.Drawing.SolidBrush $ink), (Rounded 0 0 511 511 (22 * 512 / 180))); Draw-Mark $g (512 / 180) 0 0
$b.Save((Join-Path $PSScriptRoot "fire-free-logo-512.png"), [System.Drawing.Imaging.ImageFormat]::Png)
"rendered"
