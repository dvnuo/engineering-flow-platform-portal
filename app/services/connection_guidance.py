"""Setup instructions shown in each settings connector's panel (Connectors menu).

The seed fills in *what* a member's connection points at; this fills in *where
to get the credential and what to paste*. Both halves are needed before "pick a
type and start working" is true for someone who has never held an API token.

Guidance is static content, not deployment config: it changes when a vendor
changes its token page, not per install, so it lives in code and stays
reviewable. `user_fields` lists only what the member supplies themselves — the
rest of a section arrives prefilled from the seed.

The tables are built at import time, when no request (and so no language) is
known: every string a member reads is marked with N_(), which keeps the English
as it is and makes it a catalogue key. Readers that show guidance take a copy
in the request's language from guidance_for(), all_guidance() and
connector_guidance_for() (localized() runs tv() over the marked fields).
"""
from __future__ import annotations

from typing import Any

from app.i18n import N_, tv


CONNECTION_GUIDANCE: dict[str, dict[str, Any]] = {
    "llm": {
        "title": N_("Connect your model provider"),
        "summary": N_("The assistant needs a model provider before it can answer anything."),
        "steps": [
            N_("Choose GitHub Copilot unless your administrator told you otherwise."),
            N_("Click Authorize GitHub Copilot and follow the three steps it shows."),
            N_("Come back here and click Save Settings to store the token."),
            N_("The chat model itself cannot see images. Screenshots and other images you attach are read through the Image analysis connector first; Productivity Suite in your own browser is used when that connector is not set up or fails, and for .doc, .dot and .xls files. Switch on the Local bridge connector for Productivity Suite."),
        ],
        "help_url": "https://github.com/settings/copilot",
        "help_label": N_("GitHub Copilot settings"),
        "user_fields": ["api_key"],
    },
    "image_analysis": {
        "title": N_("Connect image analysis"),
        "summary": N_("Lets the assistant read screenshots, photos and diagrams. Images go to AI Platform through the inspect-image tool, whichever model the assistant chats with."),
        "steps": [
            N_("Most members need nothing here: when your group shares an AI Platform account, this connector already follows it. Choose Customize only to use an account of your own."),
            N_("Enter the AI Platform username, password and usercase; all three are needed while the connector is on."),
            N_("Keep the model unless your administrator names another one; it is the model that reads the images, not the one you chat with."),
            N_("Turn the connector on, click Test image analysis, then Save."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["username", "password", "usercase"],
    },
    "jira": {
        "title": N_("Connect Jira"),
        "summary": N_("Lets the assistant read tickets, comment, and create issues as you."),
        "steps": [
            N_("On Atlassian Cloud (an address ending in atlassian.net): open your Atlassian account security page, create an API token, and paste it below with your Atlassian account email as the username."),
            N_("On a Jira your company hosts (Data Center): open your profile in Jira, choose Personal Access Tokens, create one, and paste it below. It needs no username."),
            N_("Name the token EFP so you can recognize it later."),
        ],
        "help_url": "https://id.atlassian.com/manage-profile/security/api-tokens",
        "help_label": N_("Create an Atlassian API token"),
        "user_fields": ["username", "token"],
    },
    "confluence": {
        "title": N_("Connect Confluence"),
        "summary": N_("Lets the assistant read and publish pages in your spaces."),
        "steps": [
            N_("On Atlassian Cloud (an address ending in atlassian.net): Confluence uses the same API token as Jira. Paste it below with your Atlassian account email as the username."),
            N_("On a Confluence your company hosts (Data Center): open your profile settings in Confluence, choose Personal Access Tokens, create one, and paste it below. It needs no username, and a token made in Jira does not work here."),
        ],
        "help_url": "https://id.atlassian.com/manage-profile/security/api-tokens",
        "help_label": N_("Create an Atlassian API token"),
        "user_fields": ["username", "token"],
    },
    "github": {
        "title": N_("Connect GitHub"),
        "summary": N_("Lets the assistant read repositories, open pull requests, and review code."),
        "steps": [
            N_("Create a personal access token with repo scope."),
            N_("For GitHub Enterprise, create it on your company's GitHub host instead."),
            N_("Paste the token below and leave the base URL as your administrator set it."),
        ],
        "help_url": "https://github.com/settings/tokens",
        "help_label": N_("Create a GitHub token"),
        "user_fields": ["api_token"],
    },
    "jenkins": {
        "title": N_("Connect Jenkins"),
        "summary": N_("Lets the assistant read build results and diagnose failing jobs."),
        "steps": [
            N_("Open your Jenkins user page and go to Configure."),
            N_("Add an API token and copy the generated value."),
            N_("Paste your Jenkins username and the token below."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["username", "token"],
    },
    "nexus": {
        "title": N_("Connect Nexus Repository"),
        "summary": N_("Lets the assistant look up artifacts and their versions in Nexus. Read-only."),
        "steps": [
            N_("Enter the Nexus base URL, for example https://nexus.example.com."),
            N_("Add a read-only account: its username with either a user token or the password. Leave both blank for anonymous read access."),
            N_("Name each instance; with several, name the one assistants should use by default."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["username", "token"],
    },
    "heet": {
        "title": N_("Connect HEET"),
        "summary": N_("Lets the assistant look up engineering metrics in HEET: applications, changes and releases, pipelines, people and code contributions. Read-only."),
        "steps": [
            N_("Paste your HEET token exactly as HEET issued it, with nothing in front of it."),
            N_("Press Test: it reads HEET with the token and tells you when the token expires."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["token"],
    },
    "splunk": {
        "title": N_("Connect Splunk"),
        "summary": N_("Lets the assistant run searches over your logs when it troubleshoots. Read-only."),
        "steps": [
            N_("Enter the Splunk management API URL with its port, usually https://splunk.example.com:8089 (not the web UI port)."),
            N_("Create an authentication token in Splunk (Settings, Tokens) and paste it; a username and password work too."),
            N_("Optionally set the default index, the default earliest time (for example -1h) and the largest result count a search may return."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["token"],
    },
    "pgsql": {
        "title": N_("Connect PostgreSQL"),
        "summary": N_("Lets the assistant inspect a database's schema and query it. Access decides whether its pgsql tool may change anything at all; the role and endpoint you enter decide what the database itself allows."),
        "steps": [
            N_("Enter the host, port (5432 unless your DBA says otherwise) and database name, one row per database."),
            N_("Access applies to every row: Read-only makes the assistant's pgsql tool refuse every statement that changes data or server state before it connects; Read-write leaves that to the database role."),
            N_("On the database side the role is the control: a login with SELECT and nothing else keeps the instance read-only for any client, whatever the assistant is asked to do."),
            N_("Keep SSL mode on require unless the servers offer a CA the runtime can verify; the statement timeout and max rows bound every query."),
            N_("The connection leaves the runtime the way the Proxy connector routes PostgreSQL; a database the runtime reaches directly goes on that proxy's No proxy list."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["username", "password"],
    },
    "mobile": {
        "title": N_("Connect BrowserStack"),
        "summary": N_("Lets you record mobile test steps on a BrowserStack real device from this computer, through the local bridge. Test runs go through your team's Jenkins pipeline."),
        "steps": [
            N_("Open your BrowserStack account settings."),
            N_("Copy your username and access key."),
            N_("Paste both below, turn the connector on, and save."),
            N_("Start the local bridge (Connectors > Local bridge), then use Test BrowserStack to check the sign-in from this computer."),
        ],
        "help_url": "https://www.browserstack.com/accounts/profile/details",
        "help_label": N_("BrowserStack account settings"),
        "user_fields": ["username", "access_key"],
    },
    "aws": {
        "title": N_("Connect AWS"),
        "summary": N_("Lets the assistant inspect AWS accounts and EKS clusters through the read-only roles you list here."),
        "steps": [
            N_("Enter the directory account aws-auth signs in with: the domain, username and password your team uses for AWS."),
            N_("Choose the provider your organisation uses. adfs-assume is the default; only saml2aws needs the IdP URL, and only assume-role needs a source profile."),
            N_("Add one row per AWS account with its 12-digit account id, a read-only role and the regions it uses, then name one of them as the default account."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": ["username", "password"],
    },
    "proxy": {
        "title": N_("Network proxy"),
        "summary": N_("Only needed if your network requires a proxy to reach the internet. Add each proxy your assistants may need, pick the default, and choose which proxy each connector uses."),
        "steps": [
            N_("Leave this off unless your administrator told you to turn it on."),
            N_("Add a proxy per route your network offers: a name, the URL exactly as your network team provided it, and a login if the proxy asks for one."),
            N_("Pick the default proxy: it is what the assistant's environment gets, and what every connector left on Default uses."),
            N_("In the table below, choose the proxy each connector goes through, or None for a service the assistant reaches directly. AWS and GitHub always use the default."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": [],
    },
    "git": {
        "title": N_("Git identity"),
        "summary": N_("The name and email that appear on commits the assistant makes for you."),
        "steps": [
            N_("Use the same name and email you use for your own commits."),
            N_("This is not a credential — it only labels authorship."),
        ],
        "help_url": None,
        "help_label": None,
        "user_fields": [],
    },
}


# The fields of an entry a member reads; everything else (help_url,
# user_fields) is data and stays as it is.
_TEXT_FIELDS = ("title", "summary", "help_label")
_TEXT_LIST_FIELDS = ("steps", "troubleshooting")


def localized(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """A copy of one guidance entry in the current request's language."""
    if not entry:
        return entry
    copy = dict(entry)
    for field in _TEXT_FIELDS:
        if copy.get(field):
            copy[field] = tv(copy[field])
    for field in _TEXT_LIST_FIELDS:
        if copy.get(field):
            copy[field] = [tv(item) for item in copy[field]]
    return copy


def guidance_for(section: str) -> dict[str, Any] | None:
    return localized(CONNECTION_GUIDANCE.get(section))


def all_guidance() -> dict[str, dict[str, Any]]:
    return {section: localized(entry) for section, entry in CONNECTION_GUIDANCE.items()}


# Local connectors run on the member's own PC and never enter a pod, so they
# get their own table. The panel under Connectors and the Help topic render the
# same entry, which is why the steps and the troubleshooting lines live here.
CONNECTOR_GUIDANCE: dict[str, dict[str, Any]] = {
    "local_bridge": {
        "title": N_("Local bridge"),
        "summary": N_("The EFP local bridge on your own PC: assistants read and operate pages in a Chrome window with your logins and, where you switch it on, work with files in folders you authorise and run command lines in your shell; the Mobile testing panel records mobile tests on BrowserStack devices from this computer."),
        "steps": [
            N_("Download the EFP local bridge package for your system from Connectors → Local bridge (Windows, macOS, or Linux; it holds the efp-bridge program, mobile-auto for mobile recordings, the installer, and a README) and unzip it into the bin folder of your home directory (%USERPROFILE%\\bin on Windows, ~/bin on macOS or Linux), overwriting any files already there. A bridge installed before this Portal was updated has to be replaced this way."),
            N_("Run the installer in the unzipped folder (double-click install-bridge.cmd on Windows; ./install-bridge.sh on macOS or Linux); it asks nothing. Then click Start bridge on the panel and allow the efp-bridge link when Chrome asks. The link passes this Portal's address to the bridge and connects the bridge to this browser: a bridge that runs already but does not know this browser shows Connect instead. A Chrome window titled EFP opens with the Portal as its only tab."),
            N_("Choose what the bridge may do, on your own computer: click Bridge settings on the panel. The browser and mobile recording are on after an install; files (the folders you authorise there) and the terminal (command lines in your own shell) are off until you switch them on. The Portal and your assistants can see these switches, never change them."),
            N_("In your chats: click Test connection, switch Enabled on and save. New chats show a Local bridge pill in the composer; the arrow next to it shows what is switched on, gives an assistant its own browser window instead of the shared one, and opens the bridge settings. When the assistant wants to do something that needs your say (a command line no rule of yours allows, a click that submits or deletes, a file about to be replaced), a card in the chat asks you first."),
            N_("Mobile recording: nothing more to install. Add your BrowserStack username and access key under Connectors → BrowserStack, then choose Recording in an assistant's chat."),
        ],
        "troubleshooting": [
            N_("Bridge not detected: it is not running. Repeat step 2; if the efp-bridge link does nothing, run install-bridge.cmd (Windows) or install-bridge.sh (macOS, Linux) again."),
            N_("The panel or the pill says Connect: the bridge runs but does not know this browser (it was started by hand, or from another browser). Click Connect and allow the efp-bridge link. Where the link is blocked, run the command shown under Start bridge in a terminal on this computer."),
            N_("The panel or the pill says the bridge is older than this Portal: stop it (end the efp-bridge process in Task Manager, or close the terminal it runs in), download the package again, run the installer, and click Start bridge."),
            N_("Start bridge seems to do nothing: the launcher runs without a window on purpose and writes each attempt to .efp/bridge/logs/bridge.log in your home folder. Read the last lines there."),
            N_("The EFP browser window is closed but the bridge shows as running: the bridge outlives the window. Click Start bridge to reopen it, or send a message; the next browser action reopens the window."),
            N_("The assistant says something is switched off (capability_disabled), or the pill's panel shows it as Off: open Bridge settings on this computer and switch it on. Files also need at least one folder there."),
            N_("A card asked for your confirmation and went away: the bridge waits five minutes for an answer, then refuses the command. Ask the assistant to try again."),
            N_("Bridge stays undetected after a Portal address change: a bridge started for the old address is still holding the port and rejects this page. Stop it (end the efp-bridge process in Task Manager, or close the terminal it runs in) and click Start bridge again."),
            N_("devtools_unavailable: Chrome refused its DevTools port. Check chrome://policy for RemoteDebuggingAllowed."),
            N_("origin_denied or a CORS error: the bridge was started for another Portal address. Restart it with --origin set to this Portal's address."),
            N_("Mobile recording says mobile-auto is missing: unzip the whole package again into the same folder; the bridge starts mobile-auto from its own folder."),
            N_("Windows SmartScreen may warn the first time efp-bridge.exe runs. Choose More info, then Run anyway."),
            N_("The EFP browser window keeps its own logins; sites protected by device-based sign-in may ask you to sign in there once."),
        ],
        "help_url": None,
        "help_label": None,
    },
}


def connector_guidance_for(key: str | None) -> dict[str, Any] | None:
    """The entry of a local connector (the Local bridge panel) in the request's language."""
    return localized(CONNECTOR_GUIDANCE.get(key)) if key else None
