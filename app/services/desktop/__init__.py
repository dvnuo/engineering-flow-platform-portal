"""The desktop app's side of the Portal (docs/DESKTOP_CONTRACT.md).

The desktop app runs a member's assistants on the member's own computer. The
connectors' command-line tools run there too, on that computer's network,
and the Portal is where they come from: the member signs the app in
(``signin``, ``tokens``), and the app then reads the member's connector
settings in the shape the tools take (``tools_config``, ``profile``) and
downloads the tools themselves (``catalogue``).
"""
