# check_mdns.ps1
# Listen for mDNS on 224.0.0.251:5353 and show packet content.
# Run while commissioning window is open in Smart+.

$udp = New-Object System.Net.Sockets.UdpClient
$udp.Client.SetSocketOption(
    [System.Net.Sockets.SocketOptionLevel]::Socket,
    [System.Net.Sockets.SocketOptionName]::ReuseAddress,
    $true
)
$udp.Client.Bind([System.Net.IPEndPoint]::new([System.Net.IPAddress]::Any, 5353))
$udp.Client.SetSocketOption(
    [System.Net.Sockets.SocketOptionLevel]::IP,
    [System.Net.Sockets.SocketOptionName]::AddMembership,
    [System.Net.Sockets.MulticastOption]::new([System.Net.IPAddress]::Parse('224.0.0.251'))
)
$ep = [System.Net.IPEndPoint]::new([System.Net.IPAddress]::Any, 0)

Write-Host 'Listening on 224.0.0.251:5353 -- open commissioning window in Smart+ now.'
Write-Host 'Ctrl+C to stop.'
Write-Host ''

function Get-AsciiSnippet($bytes) {
    $chars = foreach ($b in $bytes) {
        if ($b -ge 32 -and $b -le 126) { [char]$b } else { '.' }
    }
    -join $chars
}

try {
    while ($true) {
        $data = $udp.Receive([ref]$ep)
        $ascii = Get-AsciiSnippet $data
        $ts    = Get-Date -Format 'HH:mm:ss'
        $addr  = $ep.Address.ToString()
        $len   = $data.Length.ToString()

        $hasMatter = $ascii -match '_matter'
        $hasCM     = $ascii -match '_CM'
        $hasS      = $ascii -match '_S\d'

        if ($hasMatter -or $hasCM -or $addr -eq '192.168.1.145') {
            $tag = ''
            if ($hasMatter) { $tag = $tag + '[_matter] ' }
            if ($hasCM)     { $tag = $tag + '[_CM] ' }
            if ($hasS)      { $tag = $tag + '[_Sdisc] ' }
            Write-Host ($ts + '  ' + $addr + '  ' + $len + ' bytes  ' + $tag)
            Write-Host ('  ' + $ascii.Substring(0, [Math]::Min(120, $ascii.Length)))
            Write-Host ''
        }
    }
} finally {
    $udp.Close()
}
