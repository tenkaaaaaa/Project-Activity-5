# L1 Support NETCONF Automation (DEVASC Project)

Lets L1 Support Engineers make common router changes without CLI access.
One Python script uses **NETCONF + YANG** to change a Cisco IOS XE router
(Cisco DevNet Sandbox) and then notifies the SE Teams Webex space.

## What the script does

| Step | What happens | How |
|---|---|---|
| 1 | Shows the running-config **before** the changes | NETCONF `<get-config>` |
| 2 | Makes 3 changes | NETCONF `<edit-config>` |
| 3 | Checks each change was applied (PASS/FAIL) | `<get-config>` with subtree filters |
| 4 | Shows the running-config **after** the changes, plus a before/after diff | `<get-config>` + `difflib` |
| 5 | Posts a summary to the Webex SE Teams space | Webex REST API `/v1/messages` |

### The three changes and their YANG models

| # | Change | YANG model |
|---|---|---|
| 1 | Create `Loopback2026` with IP `10.20.26.1/32` | `ietf-interfaces` + `ietf-ip` |
| 2 | Change the description on `GigabitEthernet2` | `ietf-interfaces` |
| 3 | Set the MOTD login banner | `Cisco-IOS-XE-native` |

## Setup (one time)

The Python environment lives on the D: drive at `D:\DEVASC-NETCONF\venv`
(ncclient, xmltodict, requests and python-dotenv are already installed there).

```powershell
cd "C:\Users\Austin\Downloads\Python Projects\NetconfAutomation"
copy .env.example .env
notepad .env
```

Fill in the sandbox host, port, username and password, plus your Webex token.

If you ever need to reinstall the packages:

```powershell
D:\DEVASC-NETCONF\venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run it

```powershell
# 1. Find your Webex space's room ID and paste it into .env as WEBEX_ROOM_ID
D:\DEVASC-NETCONF\venv\Scripts\python.exe netconf_automation.py --list-rooms

# 2. Run the full workflow
D:\DEVASC-NETCONF\venv\Scripts\python.exe netconf_automation.py

# 3. (Optional) undo the three changes - the always-on sandbox is shared
D:\DEVASC-NETCONF\venv\Scripts\python.exe netconf_automation.py --rollback
```

## Output files (in `output/`)

- `running_config_before.xml` / `running_config_after.xml`: the interfaces, hostname and banner sections
- `running_config_before_full.xml` / `running_config_after_full.xml`: the complete running-config
- `running_config_diff.txt`: what changed

Use these and the console output as screenshots for the presentation.
