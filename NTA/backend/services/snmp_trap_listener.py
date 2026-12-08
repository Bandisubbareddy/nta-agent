"""
SNMP trap listener using PySNMP. Listens for standard IF-MIB
linkDown / linkUp traps (and any vendor LOS trap OIDs you add below),
resolves the sending IP to a Device row, and hands the event to the
threshold engine.

Runs in its own background thread, started from app.py, so it never
blocks the Flask request/response cycle.

Note: pysnmp 6.2.5's entity/config API uses camelCase method names
(addTransport, addV1System, openDispatcher, etc) rather than the
snake_case names used by pysnmp 7.x -- this file targets 6.2.5, which
is what requirements.txt pins.
"""
import logging
import threading
import asyncio

from pysnmp.entity import engine, config
from pysnmp.carrier.asyncio.dgram import udp
from pysnmp.entity.rfc3413 import ntfrcv

log = logging.getLogger("nta.snmp")

# Standard IF-MIB trap OIDs
OID_LINK_DOWN = "1.3.6.1.6.3.1.1.5.3"
OID_LINK_UP = "1.3.6.1.6.3.1.1.5.4"
OID_IF_DESCR = "1.3.6.1.2.1.2.2.1.2"


def _make_callback(flask_app):
    """Build the trap callback with the Flask app captured, so we can
    push an application context (needed for DB access) on every trap."""

    def callback(snmp_engine, state_reference, context_engine_id, context_name,
                 var_binds, cb_ctx):
        exec_ctx = snmp_engine.observer.getExecutionContext(
            "rfc3412.receiveMessage:request"
        )
        transport_address = exec_ctx.get("transportAddress") if exec_ctx else None
        sender_ip = str(transport_address[0]) if transport_address else "unknown"

        oid_values = {str(oid): val.prettyPrint() for oid, val in var_binds}
        trap_oid = None
        if_descr = None
        for oid, val in oid_values.items():
            if OID_LINK_DOWN in oid or OID_LINK_UP in oid:
                trap_oid = oid
            if OID_IF_DESCR in oid:
                if_descr = val

        if trap_oid is None:
            log.debug("Ignoring non link up/down trap from %s: %s", sender_ip, oid_values)
            return

        oper_status = "down" if OID_LINK_DOWN in trap_oid else "up"
        interface = if_descr or "unknown"

        with flask_app.app_context():
            from models import Device
            from services.threshold_engine import process_interface_event

            device = Device.query.filter_by(ip=sender_ip).first()
            if device is None:
                log.warning("Trap from unknown device IP %s, ignoring", sender_ip)
                return

            process_interface_event(
                flask_app.config,
                device,
                interface,
                oper_status,
                source="snmp_trap",
                raw_data=oid_values,
            )

    return callback


def start_trap_listener(flask_app):
    """Starts the PySNMP trap receiver in a daemon background thread."""

    def _run():
        # pysnmp's asyncio transport calls asyncio.get_event_loop() internally
        # (in AsyncioDispatcher.__init__ and UdpTransport's base class); that
        # only works if a loop already exists for *this* thread, which
        # background threads don't get automatically in Python 3.10+.
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

        snmp_engine = engine.SnmpEngine()

        config.addTransport(
            snmp_engine,
            udp.domainName,
            udp.UdpTransport().openServerMode(
                (flask_app.config["SNMP_TRAP_HOST"], flask_app.config["SNMP_TRAP_PORT"])
            ),
        )

        # SNMPv1/v2c community string
        config.addV1System(snmp_engine, "nta-community", flask_app.config["SNMP_COMMUNITY"])

        ntfrcv.NotificationReceiver(snmp_engine, _make_callback(flask_app))

        log.info(
            "SNMP trap listener started on %s:%s (community=%s)",
            flask_app.config["SNMP_TRAP_HOST"],
            flask_app.config["SNMP_TRAP_PORT"],
            flask_app.config["SNMP_COMMUNITY"],
        )

        snmp_engine.openDispatcher()  # blocks this thread forever

    thread = threading.Thread(target=_run, daemon=True, name="snmp-trap-listener")
    thread.start()
    return thread
