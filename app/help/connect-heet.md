---
icon: gauge
---
## What this is for

Answering questions about engineering work with the numbers HEET already
collects: how often an application releases and how long a change takes to
reach production, which changes and pipeline runs belong to it, who is in a
pod and what they contributed, how much a team uses its code assistants,
what a service costs to run. The assistant finds the right HEET endpoint,
reads what it takes and calls it through the `heet` CLI.

It reads; it never creates or changes anything in HEET.

## What to enter

- **API URL** is the address of the HEET API, the part before a path such as
  `/people/v2`.
- **HEET token** is your own HEET token. Paste it exactly as HEET issued it,
  with nothing in front of it. The assistant can see what your token can
  see, and nothing more.
- **Application name** is the name the assistant gives itself to HEET on
  every request. Leave it blank for `efp` unless HEET's owners gave you
  another name to use.
- **Name** is how the assistant addresses this instance with `--instance`.
  With several instances, the **default instance** is the one used when a
  request does not name one.

**Test** reads HEET's data update status with your token and tells you when
the token expires.

## If it stops working

An `auth_failed` result means HEET refused the token. A HEET token runs out:
**Test** shows when, and pasting a new token and saving puts it right. A
`permission_denied` result means the token is valid but may not see what was
asked for.

A request that takes very long, or returns far more than was wanted, is
usually too wide: ask for a shorter period or a smaller part of the
organisation.
