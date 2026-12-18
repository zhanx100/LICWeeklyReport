# LIC Testing Report publisher

`LICReportPublisher.exe` opens the report generator directly and accepts one or two iterations and an inclusive start/end date. It uses an organization-scoped Azure DevOps PAT with Work Items (Read) access. On first use, the application prompts for the PAT and saves it in the current Windows user's Credential Manager only after Azure DevOps accepts it. The PAT is held in memory while making HTTPS API requests and is not included in generated reports or sent to the browser. Generated HTML reports are saved beside the executable.

The publisher serves the most recently modified `LIC Testing Report (*.html)` from that same folder at a stable URL. It checks for the latest file on every request and sends `Cache-Control: no-store`, so a newly generated report appears at the same address without restarting the server. It does not expose a directory listing or serve unrelated files.

Closing the report generator stops a publisher process that it started. A publisher that was already running independently, such as one started at logon, continues running.

Each generated online report has a **Refresh** button beside its title. The publisher injects a CSRF token into the served page and requires it for refresh requests; requests with an explicit cross-origin `Origin` are rejected. The button resubmits that report's selected iterations and inclusive date range, which the publisher verifies against the latest report before re-querying Azure DevOps and replacing it. The PAT remains in the Windows Credential Manager on the host and is not sent to the browser. The publisher has no login: anyone who can reach it on the LAN can read the report and trigger a refresh, so use it only on a trusted network.

## Start and stop

The packaged publisher can be registered to start automatically at the current user's Windows logon and started immediately:

```powershell
& "D:\Work\Automation\SpotCheck\WeeklyReport\LICReportPublisher.exe" --install-autostart
```

To run it only for the current session, use `--serve`. To remove the logon startup entry, use `--remove-autostart`. This uses the current user's `Run` registry key and does not require administrator privileges. Server logs are written to `%LOCALAPPDATA%\SpotCheck\ReportPublisher\server.log`. For source-based development, `publish_report.py` also supports the same switches.

The server binds only to a private IPv4 address selected from the active network connection, on TCP port `8765`. Share the resulting `http://<LAN-IP>:8765/` address with the team. The address can change if the network assigns this computer a different IP.

## Network access

This mode has no login and uses plain HTTP, as requested. Anyone able to reach this computer on the local network can read the latest report. Do not use it on a public or untrusted network.

Windows Firewall can block inbound requests even while the server is running. If permitted by company policy, an administrator can add a narrowly scoped inbound rule for the current Public network profile:

```powershell
New-NetFirewallRule -DisplayName "SpotCheck Report Publisher (TCP 8765)" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8765 -RemoteAddress LocalSubnet -Profile Public
```

Otherwise, ask IT to allow TCP port `8765` from the local subnet. Do not disable the firewall or expose this port to the Internet.
