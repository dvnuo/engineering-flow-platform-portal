---
icon: laptop
---
## What this is for

The EFP local bridge is one program on your PC, `efp-bridge`. What it may do
there is yours to decide, on its own settings page on your computer: it has
one switch for each of four things.

- **Browser** (on after an install): the assistant drives a separate Chrome
  window that belongs to EFP. It uses that window's logins, so internal sites
  work without sharing credentials. A click that submits, deletes, pays or
  sends waits for your confirmation in the chat.
- **One window, or one per assistant**: by default every assistant drives the
  same EFP window and they take turns in it. Click the arrow next to the
  Local bridge pill in the composer and pick *Own window* to give that
  assistant a separate Chrome window and profile: sign in there once, and it
  works while other assistants use the shared window. The pill then shows a
  window icon instead of the globe. The choice is kept per assistant in this
  browser; the window opens on the first browser action, or from that panel.
- **Files** (off until you switch it on): the assistant reads and writes
  files inside the folders you authorise in the bridge settings, each for
  reading or for writing, and copies files between those folders and its
  workspace. Nothing outside those folders is reached this way, and replacing
  a file that exists asks you first.
- **Terminal** (off until you switch it on): the assistant runs command lines
  in your own shell, as you. A shell can start any program and read any file
  you can, so the folders above do not limit it. Rules you keep in the bridge
  settings say which command lines run without asking; every other one waits
  for your confirmation in the chat, where you can allow it once, for that
  chat, or always.
- **Mobile recording** (on after an install): the Mobile testing panel in an
  assistant's chat starts a BrowserStack device from this computer and records
  what you do in Appium Inspector. The bridge runs `mobile-auto` from its own
  folder; see *Mobile scenario testing*.

Nothing runs unless a chat is open in this browser tab and the Local bridge
pill in its composer is on. The Portal and your assistants can see what is
switched on; only you, on your own computer, can change it. The bridge
answers this browser alone: the Start bridge link hands it a key this browser
keeps, and it writes every command it runs to a log on your computer, which
its settings page shows.
