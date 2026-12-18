LICReportPublisher.exe - Runtime Requirements
============================================

Required
--------
1. Windows. This is a Windows executable.
2. Before generating a report, create an organization-scoped Azure DevOps
   personal access token (PAT) with only Work Items (Read) access and an
   expiration that follows your organization's policy. On first use, the
   application securely prompts for the PAT and saves it in the current
   Windows user's Credential Manager after Azure DevOps accepts it.

Account and network access
--------------------------
• The PAT owner must have Work Items read access to the AspenTech Azure DevOps
  project.
• The computer must be able to connect to Azure DevOps (dev.azure.com). Follow
  your organization's proxy and network policies.
• Place the EXE in a folder where it can write files. Generated HTML reports
  are saved in the same folder as the EXE.

Authentication troubleshooting
------------------------------
If the program reports HTTP 401, check that the PAT is active and includes
Work Items (Read). To replace a saved PAT, delete the generic credential named
LICTestingReportPublisher/AzureDevOps/aspentechnology from Windows Credential
Manager, then run the application again. An HTTP 403 means the PAT owner does
not have the required project permission.

Not required
------------
Python, Node.js, and Azure DevOps command-line tools do not need to be installed
separately. The application components required to run are included in
LICReportPublisher.exe.

Local network publishing (optional)
-----------------------------------
After generating a report, the application starts a local HTTP publishing
server on TCP port 8765. To let other devices on your local network access
reports, Windows Firewall may need an inbound rule for this port. Restrict
the rule to the local subnet and follow your organization's IT policies.

The publishing server has no sign-in and uses HTTP. Use it only on a trusted
local network; do not expose the port to the Internet. If the firewall blocks
access, the report is still saved in the EXE's folder and can be opened locally
as an HTML file.
