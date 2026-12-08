"""
DEVASC Project - L1 Support NETCONF Automation
=============================================

Automates a common L1 Support Engineer request flow on a Cisco IOS XE router
(Cisco DevNet Sandbox - Catalyst 8000v) using NETCONF + YANG:

  1. Verify the current running-config        (NETCONF <get-config>)
  2. Make three changes to the configuration   (NETCONF <edit-config>)
       a. Create a Loopback interface with an IPv4 address  (ietf-interfaces + ietf-ip)
       b. Change the description of an existing interface   (ietf-interfaces)
       c. Set the login banner (MOTD)                       (Cisco-IOS-XE-native)
  3. Verify each change                       (<get-config> with subtree filters)
  4. Verify the new running-config            (before/after snapshot + diff)
  5. Notify the WebEx SE Teams space          (Webex REST API)

Usage:
  python netconf_automation.py               # run the full workflow
  python netconf_automation.py --rollback    # undo the three changes (be nice to the shared sandbox)
  python netconf_automation.py --list-rooms  # list your Webex spaces to find the room ID
"""

import argparse
import difflib
import os
import sys
from datetime import datetime
from pathlib import Path
from xml.dom import minidom

import requests
import xmltodict
from dotenv import load_dotenv
from ncclient import manager
from ncclient.operations import RPCError

# Windows consoles default to cp1252, which cannot print the emoji used in the Webex message
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "output"
load_dotenv(BASE_DIR / ".env")

# ---------------------------------------------------------------------------
# Settings (all come from the .env file - see .env.example)
# ---------------------------------------------------------------------------
DEVICE = {
    "host": os.getenv("NETCONF_HOST", ""),
    "port": int(os.getenv("NETCONF_PORT", "830")),
    "username": os.getenv("NETCONF_USER", ""),
    "password": os.getenv("NETCONF_PASS", ""),
}

LOOPBACK_ID = os.getenv("LOOPBACK_ID", "2026")
LOOPBACK_IP = os.getenv("LOOPBACK_IP", "10.20.26.1")
LOOPBACK_MASK = os.getenv("LOOPBACK_MASK", "255.255.255.255")
LOOPBACK_DESC = os.getenv("LOOPBACK_DESC", "Created by L1 NETCONF automation")

DESC_INTERFACE = os.getenv("DESC_INTERFACE", "GigabitEthernet2")
DESC_TEXT = os.getenv("DESC_TEXT", "Customer link - updated by L1 via NETCONF")

BANNER_TEXT = os.getenv(
    "BANNER_TEXT",
    "Authorized access only! This device is managed by NETCONF automation.",
)

WEBEX_TOKEN = os.getenv("WEBEX_TOKEN", "")
WEBEX_ROOM_ID = os.getenv("WEBEX_ROOM_ID", "")
TEAM_NAME = os.getenv("TEAM_NAME", "DEVASC DevOps Team")

WEBEX_API = "https://webexapis.com/v1"

# YANG namespaces used by this project
NS_IF = "urn:ietf:params:xml:ns:yang:ietf-interfaces"
NS_IP = "urn:ietf:params:xml:ns:yang:ietf-ip"
NS_IANA = "urn:ietf:params:xml:ns:yang:iana-if-type"
NS_NATIVE = "http://cisco.com/ns/yang/Cisco-IOS-XE-native"
NS_NC = "urn:ietf:params:xml:ns:netconf:base:1.0"

REQUIRED_MODELS = ["ietf-interfaces", "ietf-ip", "Cisco-IOS-XE-native"]


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def banner(title):
    line = "=" * 70
    print(f"\n{line}\n {title}\n{line}")


def pretty_xml(xml_string):
    """Indent an XML string and drop the blank lines minidom leaves behind."""
    pretty = minidom.parseString(xml_string).toprettyxml(indent="  ")
    return "\n".join(line for line in pretty.splitlines() if line.strip())


def as_list(value):
    """xmltodict returns a dict for one element and a list for many."""
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def text_of(value):
    """xmltodict returns a dict for elements that carry attributes."""
    if isinstance(value, dict):
        return value.get("#text", "")
    return value or ""


def save_file(name, content):
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / name
    path.write_text(content, encoding="utf-8")
    return path


def check_settings(need_netconf=True, need_webex=True):
    missing = []
    if need_netconf:
        missing += [k for k in ("NETCONF_HOST", "NETCONF_USER", "NETCONF_PASS") if not os.getenv(k)]
    if need_webex:
        missing += [k for k in ("WEBEX_TOKEN", "WEBEX_ROOM_ID") if not os.getenv(k)]
    if missing:
        print("Missing settings in .env: " + ", ".join(missing))
        print("Copy .env.example to .env and fill them in.")
        sys.exit(1)


# ---------------------------------------------------------------------------
# NETCONF - connect and read
# ---------------------------------------------------------------------------
def connect():
    print(f"Connecting to {DEVICE['host']}:{DEVICE['port']} over NETCONF (SSH)...")
    return manager.connect(
        host=DEVICE["host"],
        port=DEVICE["port"],
        username=DEVICE["username"],
        password=DEVICE["password"],
        hostkey_verify=False,
        device_params={"name": "iosxe"},
        look_for_keys=False,
        allow_agent=False,
        timeout=90,
    )


YANG_LIBRARY_FILTER = (
    "subtree",
    '<modules-state xmlns="urn:ietf:params:xml:ns:yang:ietf-yang-library">'
    "<module><name/><revision/></module></modules-state>",
)


def check_capabilities(m):
    """
    Show that the router supports the YANG models we rely on.
    Newer IOS XE releases (NETCONF 1.1) list most models in the ietf-yang-library
    instead of the <hello> capabilities, so both places are checked.
    """
    banner("YANG models supported by the device")
    caps = list(m.server_capabilities)
    models = {}
    for c in caps:
        if "module=" in c:
            name = c.split("module=")[1].split("&")[0]
            rev = c.split("revision=")[1].split("&")[0] if "revision=" in c else ""
            models[name] = rev
    try:
        lib = xmltodict.parse(m.get(filter=YANG_LIBRARY_FILTER).data_xml)["data"]
        for mod in as_list(((lib or {}).get("modules-state") or {}).get("module")):
            models.setdefault(mod.get("name"), mod.get("revision") or "")
    except RPCError:
        pass  # device has no yang-library; the <hello> list is all we have
    for model in REQUIRED_MODELS:
        if model in models:
            print(f"  [OK]      {model} (revision {models[model] or 'n/a'})")
        else:
            print(f"  [MISSING] {model}")
    print(f"  ({len(models)} YANG modules supported in total)")


# Subtree filters are passed as ("subtree", xml) - or a list of xml strings for
# several top-level elements - so ncclient wraps them in a correctly namespaced
# <filter type="subtree"> element.
RUNNING_CONFIG_FILTER = [
    f'<interfaces xmlns="{NS_IF}"/>',
    f'<native xmlns="{NS_NATIVE}"><hostname/><banner/></native>',
]


def get_running_config(m, label):
    """
    Pull the running-config:
      - the FULL running-config is saved to output/ (it is very long),
      - the parts we touch (interfaces, hostname, banner) are printed.
    """
    full = m.get_config(source="running").data_xml
    full_path = save_file(f"running_config_{label}_full.xml", pretty_xml(full))

    focused = m.get_config(source="running", filter=RUNNING_CONFIG_FILTER).data_xml
    focused_pretty = pretty_xml(focused)
    focused_path = save_file(f"running_config_{label}.xml", focused_pretty)

    print_config_summary(focused)
    print(f"\n  Full running-config saved to:   {full_path}")
    print(f"  Focused running-config saved to: {focused_path}")
    return focused_pretty


def print_config_summary(data_xml):
    data = xmltodict.parse(data_xml)["data"] or {}
    native = data.get("native") or {}
    motd = ((native.get("banner") or {}).get("motd") or {}).get("banner", "(none)")

    print(f"  Hostname : {native.get('hostname', '(unknown)')}")
    print(f"  Banner   : {text_of(motd)}")
    print("  Interfaces:")
    print(f"    {'Name':<22} {'Enabled':<8} {'IPv4':<18} Description")
    interfaces = as_list((data.get("interfaces") or {}).get("interface"))
    for intf in interfaces:
        ipv4 = intf.get("ipv4") or {}
        addr = as_list(ipv4.get("address"))
        ip = addr[0].get("ip", "") if addr else ""
        print(
            f"    {text_of(intf.get('name')):<22} {str(intf.get('enabled', '')):<8} "
            f"{ip:<18} {text_of(intf.get('description'))}"
        )


# ---------------------------------------------------------------------------
# NETCONF - the three configuration changes
# ---------------------------------------------------------------------------
def change_1_loopback():
    """Change 1 - create a Loopback interface with an IPv4 address (ietf-interfaces + ietf-ip)."""
    return f"""
<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
  <interfaces xmlns="{NS_IF}">
    <interface>
      <name>Loopback{LOOPBACK_ID}</name>
      <description>{LOOPBACK_DESC}</description>
      <type xmlns:ianaift="{NS_IANA}">ianaift:softwareLoopback</type>
      <enabled>true</enabled>
      <ipv4 xmlns="{NS_IP}">
        <address>
          <ip>{LOOPBACK_IP}</ip>
          <netmask>{LOOPBACK_MASK}</netmask>
        </address>
      </ipv4>
    </interface>
  </interfaces>
</config>
"""


def change_2_description():
    """Change 2 - update the description of an existing interface (ietf-interfaces)."""
    return f"""
<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
  <interfaces xmlns="{NS_IF}">
    <interface>
      <name>{DESC_INTERFACE}</name>
      <description>{DESC_TEXT}</description>
    </interface>
  </interfaces>
</config>
"""


def change_3_banner():
    """Change 3 - set the MOTD login banner (Cisco-IOS-XE-native)."""
    return f"""
<config xmlns="urn:ietf:params:xml:ns:netconf:base:1.0">
  <native xmlns="{NS_NATIVE}">
    <banner>
      <motd>
        <banner>{BANNER_TEXT}</banner>
      </motd>
    </banner>
  </native>
</config>
"""


CHANGES = [
    ("Create Loopback" + LOOPBACK_ID + f" ({LOOPBACK_IP}/{LOOPBACK_MASK})", change_1_loopback),
    (f"Set description on {DESC_INTERFACE}", change_2_description),
    ("Set MOTD login banner", change_3_banner),
]


def apply_changes(m):
    banner("STEP 2 - Applying three configuration changes (NETCONF <edit-config>)")
    for number, (title, build_payload) in enumerate(CHANGES, start=1):
        payload = build_payload()
        print(f"\n  Change {number}: {title}")
        print("  Payload sent:")
        print("    " + pretty_xml(payload).replace("\n", "\n    "))
        reply = m.edit_config(target="running", config=payload)
        print(f"  Result: {'<ok/>' if reply.ok else reply}")


# ---------------------------------------------------------------------------
# NETCONF - verify each change
# ---------------------------------------------------------------------------
def get_interface(m, name):
    flt = ("subtree", f'<interfaces xmlns="{NS_IF}"><interface><name>{name}</name></interface></interfaces>')
    data = xmltodict.parse(m.get_config(source="running", filter=flt).data_xml)["data"]
    if not data:
        return {}
    for intf in as_list((data.get("interfaces") or {}).get("interface")):
        if text_of(intf.get("name")) == name:
            return intf
    return {}


def get_motd(m):
    flt = ("subtree", f'<native xmlns="{NS_NATIVE}"><banner><motd/></banner></native>')
    data = xmltodict.parse(m.get_config(source="running", filter=flt).data_xml)["data"]
    native = (data or {}).get("native") or {}
    motd = ((native.get("banner") or {}).get("motd") or {}).get("banner")
    return text_of(motd)


def verify_changes(m):
    banner("STEP 3 - Verifying each change")
    results = []

    loop = get_interface(m, f"Loopback{LOOPBACK_ID}")
    addr = as_list((loop.get("ipv4") or {}).get("address"))
    got_ip = addr[0].get("ip") if addr else None
    results.append((
        f"Loopback{LOOPBACK_ID} exists with IP {LOOPBACK_IP}",
        bool(loop) and got_ip == LOOPBACK_IP,
        f"found ip={got_ip}",
    ))

    intf = get_interface(m, DESC_INTERFACE)
    got_desc = text_of(intf.get("description"))
    results.append((
        f"{DESC_INTERFACE} description updated",
        got_desc == DESC_TEXT,
        f"found '{got_desc}'",
    ))

    motd = get_motd(m)
    results.append((
        "MOTD banner set",
        BANNER_TEXT in motd,
        f"found '{motd.strip()}'",
    ))

    for check, passed, detail in results:
        print(f"  [{'PASS' if passed else 'FAIL'}] {check}  -> {detail}")
    return results


# ---------------------------------------------------------------------------
# Rollback (undo the three changes)
# ---------------------------------------------------------------------------
def rollback(m):
    banner("ROLLBACK - removing the three changes")
    payloads = [
        (f"Remove Loopback{LOOPBACK_ID}", f"""
<config xmlns="{NS_NC}" xmlns:nc="{NS_NC}">
  <interfaces xmlns="{NS_IF}">
    <interface nc:operation="remove"><name>Loopback{LOOPBACK_ID}</name></interface>
  </interfaces>
</config>"""),
        (f"Remove description from {DESC_INTERFACE}", f"""
<config xmlns="{NS_NC}" xmlns:nc="{NS_NC}">
  <interfaces xmlns="{NS_IF}">
    <interface>
      <name>{DESC_INTERFACE}</name>
      <description nc:operation="remove"/>
    </interface>
  </interfaces>
</config>"""),
        ("Remove MOTD banner", f"""
<config xmlns="{NS_NC}" xmlns:nc="{NS_NC}">
  <native xmlns="{NS_NATIVE}">
    <banner><motd nc:operation="remove"/></banner>
  </native>
</config>"""),
    ]
    for title, payload in payloads:
        try:
            reply = m.edit_config(target="running", config=payload)
            print(f"  {title}: {'<ok/>' if reply.ok else reply}")
        except RPCError as err:
            print(f"  {title}: skipped ({err.message})")


# ---------------------------------------------------------------------------
# Webex notification
# ---------------------------------------------------------------------------
def webex_headers():
    return {"Authorization": f"Bearer {WEBEX_TOKEN}", "Content-Type": "application/json"}


def send_webex_message(results):
    banner("STEP 5 - Sending notification to WebEx SE Teams space")
    all_passed = all(passed for _, passed, _ in results)
    status = "SUCCESS ✅" if all_passed else "COMPLETED WITH ERRORS ⚠️"
    lines = "\n".join(
        f"- {'✅' if passed else '❌'} {check}" for check, passed, _ in results
    )
    markdown = (
        f"**Network change notification - {status}**\n\n"
        f"**Device:** {DEVICE['host']}\n"
        f"**Time:** {datetime.now():%Y-%m-%d %H:%M:%S}\n"
        f"**Method:** NETCONF + YANG (ietf-interfaces, ietf-ip, Cisco-IOS-XE-native)\n\n"
        f"**Changes applied and verified:**\n{lines}\n\n"
        f"_Sent automatically by the {TEAM_NAME} L1 automation tool._"
    )
    resp = requests.post(
        f"{WEBEX_API}/messages",
        headers=webex_headers(),
        json={"roomId": WEBEX_ROOM_ID, "markdown": markdown},
        timeout=30,
    )
    if resp.ok:
        print(f"  Message sent (id {resp.json().get('id', '')[:20]}...)")
        print("\n  Message content:\n    " + markdown.replace("\n", "\n    "))
    else:
        print(f"  Webex error {resp.status_code}: {resp.text}")


def list_webex_rooms():
    check_settings(need_netconf=False, need_webex=False)
    if not WEBEX_TOKEN:
        print("Set WEBEX_TOKEN in .env first.")
        sys.exit(1)
    resp = requests.get(f"{WEBEX_API}/rooms", headers=webex_headers(), params={"max": 50}, timeout=30)
    resp.raise_for_status()
    print(f"{'Space title':<40} Room ID")
    for room in resp.json().get("items", []):
        print(f"{room['title'][:39]:<40} {room['id']}")


# ---------------------------------------------------------------------------
# Main workflow
# ---------------------------------------------------------------------------
def run_workflow():
    check_settings()
    with connect() as m:
        check_capabilities(m)

        banner("STEP 1 - Current running-config (BEFORE changes)")
        before = get_running_config(m, "before")

        apply_changes(m)

        results = verify_changes(m)

        banner("STEP 4 - New running-config (AFTER changes)")
        after = get_running_config(m, "after")

        banner("Running-config differences (before -> after)")
        diff = "\n".join(difflib.unified_diff(
            before.splitlines(), after.splitlines(),
            fromfile="running-config BEFORE", tofile="running-config AFTER", lineterm="",
        ))
        print(diff or "  (no differences)")
        save_file("running_config_diff.txt", diff)

    send_webex_message(results)
    banner("Done. All output files are in the 'output' folder.")


def main():
    parser = argparse.ArgumentParser(description="L1 Support NETCONF automation (DEVASC project)")
    parser.add_argument("--rollback", action="store_true", help="undo the three changes")
    parser.add_argument("--list-rooms", action="store_true", help="list Webex spaces and their room IDs")
    args = parser.parse_args()

    try:
        if args.list_rooms:
            list_webex_rooms()
        elif args.rollback:
            check_settings(need_webex=False)
            with connect() as m:
                rollback(m)
        else:
            run_workflow()
    except RPCError as err:
        print(f"\nNETCONF error from the device: {err.message}")
        sys.exit(1)
    except Exception as err:  # keep the error readable for L1 users
        print(f"\nError: {type(err).__name__}: {err}")
        sys.exit(1)


if __name__ == "__main__":
    main()
