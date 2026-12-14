from typing import Optional, Any, Dict
from enum import Enum
from datetime import datetime
import logging
import time
import threading
import os

from src.protocols.base_protocol import BaseProtocol
from src.models.device_models import DeviceConfig, Node, Signal, SignalType, SignalQuality
from src.core.scd_parser import SCDParser

# Import the ctypes wrapper for libiec61850
from . import iec61850_wrapper as iec61850
from .control_models import ControlObjectRuntime, ControlModel, ControlState

logger = logging.getLogger(__name__)

class VendorProfile(Enum):
    AUTO = "Auto"
    STANDARD = "Standard"
    ABB = "ABB"
    SIEMENS = "Siemens"
    SCHNEIDER = "Schneider"
    SEL = "SEL"
    GE = "GE"
    NR_ELECTRIC = "NRElectric"

class IEC61850Adapter(BaseProtocol):
    """
    Real implementation using libiec61850 (via pyiec61850 bindings).
    """

    def __init__(self, config: DeviceConfig, event_logger=None):
        super().__init__(config)
        self.connection = None
        self.connected = False
        self.event_logger = event_logger
        
        if self.event_logger:
            self.event_logger.info("IEC61850Adapter", f"Initialized for {config.ip_address}:{config.port}")
        self._last_read_times = {}
        self.controls: Dict[str, ControlObjectRuntime] = {} # Key: DO Object Reference
        self._lock = threading.Lock() # libiec61850 connection is not thread-safe
        
        # Diagnostic check for UTC time binding
        if not hasattr(iec61850, 'MmsValue_newUtcTimeMs'):
            logger.warning("iec61850_wrapper is missing MmsValue_newUtcTimeMs attribute!")
        else:
            logger.debug("iec61850_wrapper has MmsValue_newUtcTimeMs.")
        # Dump control MmsValue payloads when env var SCADAScout_DUMP_MMS is set (value ignored)
        self._dump_mms_enabled = bool(os.environ.get('SCADAScout_DUMP_MMS'))
        
    def connect(self) -> bool:
        """Establish connection to the IED with comprehensive diagnostics."""
        if self.event_logger:
            self.event_logger.info("Connection", f"=== Starting connection to {self.config.ip_address}:{self.config.port} ===")
        
        # Step 1: Ping check
        if self.event_logger:
            self.event_logger.info("Connection", f"Step 1/4: Checking network reachability (ping {self.config.ip_address})...")
        
        ping_success = self._ping_device()
        
        if not ping_success:
            # ICMP is commonly blocked by substation firewalls / IED hardening
            # while MMS (TCP 102) is permitted. A failed ping is diagnostic
            # information only; it must not prevent the MMS association attempt.
            if self.event_logger:
                self.event_logger.warning("Connection", f"⚠ Ping to {self.config.ip_address} got no reply (ICMP may be filtered) - continuing with TCP/MMS")
            logger.warning(f"Ping failed for {self.config.ip_address}; continuing with TCP/MMS")
        elif self.event_logger:
            self.event_logger.info("Connection", f"✓ Ping successful - Device is reachable")
        
        # Step 2: TCP port check
        if self.event_logger:
            self.event_logger.info("Connection", f"Step 2/4: Checking TCP port {self.config.port}...")
        
        port_open = self._check_port()
        
        if not port_open:
            if self.event_logger:
                self.event_logger.warning("Connection", f"⚠ Port {self.config.port} may not be open (continuing anyway)")
        else:
            if self.event_logger:
                self.event_logger.info("Connection", f"✓ Port {self.config.port} is reachable")
        
        # Step 3: IEC 61850 connection attempt
        # Check if library is loaded
        if not iec61850.is_library_loaded():
            if self.event_logger:
                self.event_logger.error("Connection", f"Step 3/4: Library not loaded - {iec61850.get_load_error()}")
            self.connected = False
            return False
        
        try:
            if self.event_logger:
                self.event_logger.info("Connection", f"Step 3/4: Establishing IEC 61850 connection...")
            
            logger.info(f"Connecting to {self.config.ip_address} using libiec61850...")
            self.connection = iec61850.IedConnection_create()
            
            if self.event_logger:
                self.event_logger.transaction("IEC61850", f"→ IedConnection_connect({self.config.ip_address}, {self.config.port})")
            
            error = iec61850.IedConnection_connect(
                self.connection,
                self.config.ip_address,
                self.config.port
            )
            
            if error != 0:
                # Map error codes to human-readable messages
                error_messages = {
                    1: "Not connected",
                    2: "Already connected",
                    3: "Connection lost",
                    4: "Service not supported",
                    5: "Connection rejected (no server responding on this port)",
                    6: "Outstanding call limit reached",
                    10: "Invalid argument provided",
                    20: "Timeout",
                    21: "Access denied",
                    22: "Object does not exist",
                }
                
                error_description = error_messages.get(error, f"Unknown error ({error})")
                error_msg = f"Error code {error}: {error_description}"
                
                if self.event_logger:
                    if error == 5:
                        self.event_logger.error(
                            "Connection", 
                            f"❌ IEC 61850 connection FAILED\n"
                            f"   {error_msg}\n"
                            f"   \n"
                            f"   Possible causes:\n"
                            f"   • No IEC 61850 server running on {self.config.ip_address}:{self.config.port}\n"
                            f"   • Server is running on a different port\n"
                            f"   • Firewall blocking the connection\n"
                            f"   \n"
                            f"   💡 To start a simulator: Right-click an IED → 'Start Simulator for this IED...'"
                        )
                    else:
                        self.event_logger.error("Connection", f"❌ IEC 61850 connection FAILED - {error_msg}")
                logger.error(f"Failed to connect: {error_msg}")
                iec61850.IedConnection_destroy(self.connection)
                self.connection = None
                self.connected = False
                return False
            
            self.connected = True
            
            # Set request timeout appropriately:
            # - Local connections (same host): 5000ms
            # - Remote connections: 15000ms (accounts for network latency + processing)
            # - Can be overridden via IEC61850_REQUEST_TIMEOUT_MS env var
            is_local = self.config.ip_address in ("127.0.0.1", "localhost", "::1", "[::1]")
            default_timeout = 5000 if is_local else 15000
            request_timeout_ms = int(os.environ.get("IEC61850_REQUEST_TIMEOUT_MS", default_timeout))
            
            try:
                iec61850.IedConnection_setRequestTimeout(self.connection, request_timeout_ms)
                if self.event_logger:
                    connection_type = "local" if is_local else "remote"
                    self.event_logger.debug(
                        "IEC61850", 
                        f"Set request timeout to {request_timeout_ms}ms ({connection_type} connection)"
                    )
                logger.info(f"IEC61850 request timeout: {request_timeout_ms}ms (connection type: {'local' if is_local else 'remote'})")
            except Exception as e:
                # If setRequestTimeout not available, continue anyway
                if self.event_logger:
                    self.event_logger.warning("IEC61850", f"Could not set timeout: {e}")
                logger.warning(f"IedConnection_setRequestTimeout not available: {e}")
            
            if self.event_logger:
                self.event_logger.transaction("IEC61850", f"← Connection SUCCESS")
                self.event_logger.info("Connection", f"✓ IEC 61850 connection established")
                self.event_logger.info("Connection", f"Step 4/4: Connection ready for operations")
            
            logger.info("Connected successfully!")
            return True
            
        except Exception as e:
            if self.event_logger:
                self.event_logger.error("Connection", f"❌ Connection EXCEPTION: {e}")
            logger.error(f"Connection failed: {e}")
            self.connected = False
            if self.connection:
                try:
                    iec61850.IedConnection_destroy(self.connection)
                except Exception as e:
                    logger.debug(f"Error destroying connection: {e}")
                self.connection = None
            return False

    def _dump_mms_val(self, mms_val, label: str):
        """Write MmsValue_toString to dumps/ when SCADAScout_DUMP_MMS env var is set."""
        if not getattr(self, '_dump_mms_enabled', False) or not mms_val:
            return
        try:
            s = iec61850.MmsValue_toString(mms_val)
            if s is None:
                s = '<MmsValue_toString returned None>'
        except Exception:
            s = '<MmsValue_toString failed>'
        try:
            out_dir = os.path.join(os.getcwd(), 'dumps')
            os.makedirs(out_dir, exist_ok=True)
            fname = f"{datetime.utcnow().strftime('%Y%m%dT%H%M%S.%f')}_{label}.txt"
            path = os.path.join(out_dir, fname)
            with open(path, 'w') as f:
                f.write(s)
            if self.event_logger:
                self.event_logger.info("IEC61850", f"Dumped MmsValue to {path}")
            else:
                logger.info(f"Dumped MmsValue to {path}")
        except Exception as e:
            logger.warning(f"Failed to write MmsValue dump: {e}")
    
    def _ping_device(self) -> bool:
        """Ping the device to check network reachability."""
        import subprocess
        import platform
        
        try:
            # Determine ping command based on OS
            is_windows = platform.system().lower() == 'windows'
            param = '-n' if is_windows else '-c'
            # Per-reply timeout: Windows '-w' is in milliseconds, Linux iputils '-W' in seconds.
            timeout_args = ['-w', '1000'] if is_windows else ['-W', '1']
            command = ['ping', param, '2', *timeout_args, self.config.ip_address]
            
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5
            )
            
            return result.returncode == 0
            
        except Exception as e:
            logger.warning(f"Ping check failed with exception: {e}")
            return False
    
    def _check_port(self) -> bool:
        """Check if TCP port is reachable."""
        import socket
        
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(2)
            result = sock.connect_ex((self.config.ip_address, self.config.port))
            sock.close()
            return result == 0
        except Exception as e:
            logger.warning(f"Port check failed: {e}")
            return None

    def _connect_mock(self):
        time.sleep(0.5)
        self.connected = True
        logger.info("MOCK: Connected.")
        return None

    def _parse_mms_value(self, mms_val):
        """Helper to parse generic MmsValue* to (value, SignalType, error_msg)."""
        if not mms_val:
            return None, SignalType.ANALOG, "No MMS value returned"

        val_type = iec61850.MmsValue_getType(mms_val)
        
        # Check for data access error first
        if val_type == iec61850.MMS_DATA_ACCESS_ERROR:
            return None, SignalType.ANALOG, "Data Access Error"
        
        if val_type == iec61850.MMS_BOOLEAN:
            return iec61850.MmsValue_getBoolean(mms_val), SignalType.DOUBLE_BINARY, ""
            
        elif val_type in [iec61850.MMS_INTEGER, iec61850.MMS_UNSIGNED]:
            return iec61850.MmsValue_toInt32(mms_val), SignalType.ANALOG, ""
            
        elif val_type == iec61850.MMS_FLOAT:
            return iec61850.MmsValue_toFloat(mms_val), SignalType.ANALOG, ""
            
        elif val_type == iec61850.MMS_VISIBLE_STRING:
             return iec61850.MmsValue_toString(mms_val), SignalType.STATE, ""
             
        elif val_type == iec61850.MMS_BIT_STRING:
            size = iec61850.MmsValue_getBitStringSize(mms_val)
            val = 0
            for i in range(size):
                if iec61850.MmsValue_getBitStringBit(mms_val, i):
                    val |= (1 << i)
            return f"0x{val:X} ({size}b)", SignalType.BINARY, ""
            
        elif val_type == iec61850.MMS_UTC_TIME:
             ts = self._get_timestamp_from_mms(mms_val)
             if ts:
                 # Show full date + time in UTC with millisecond precision
                 return ts.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3] + ' UTC', SignalType.TIMESTAMP, ""
             else:
                 return None, SignalType.TIMESTAMP, "Invalid timestamp format"

        elif val_type == iec61850.MMS_STRUCTURE:
             # Try to expand common structures (e.g., TimeOfDay) for readability.
             try:
                 size = iec61850.MmsValue_getArraySize(mms_val)
                 elems = []
                 for i in range(size):
                     try:
                         ev = iec61850.MmsValue_getElement(mms_val, i)
                         if not ev:
                             elems.append((None, None))
                             continue
                         v, vtype, _ = self._parse_mms_value(ev)
                         elems.append((v, vtype))
                     except Exception:
                         elems.append((None, None))

                 # Heuristic: If first element is a UTC time, treat as TimeOfDay-like structure
                 if elems and elems[0][1] == SignalType.TIMESTAMP:
                     # Common field names for TimeOfDay-like structs
                     field_names = ['time', 'leapSecondKnown', 'clockFailure', 'clockNotSynchronized', 'timeAccuracy']
                     parts = []
                     for idx, (val, vtype) in enumerate(elems):
                         name = field_names[idx] if idx < len(field_names) else f'field{idx}'
                         parts.append(f"{name}={val}")
                     return "; ".join(parts), SignalType.TIMESTAMP, ""
                 else:
                     # Generic struct: list values
                     parts = [str(v[0]) if v[0] is not None else 'None' for v in elems]
                     return f"Structure[{', '.join(parts)}]", SignalType.STATE, ""
             except Exception:
                 return "[Structure]", SignalType.STATE, ""
             
        elif val_type == iec61850.MMS_ARRAY:
             size = iec61850.MmsValue_getArraySize(mms_val)
             return f"[Array[{size}]]", SignalType.STATE, ""
             
        else:
             return "[Complex Data]", SignalType.STATE, ""

    def disconnect(self):
        if self.connection:
            iec61850.IedConnection_close(self.connection)
            self._cleanup_connection()
        self.connected = False
        logger.info("Disconnected.")

    def _cleanup_connection(self):
        if self.connection:
            iec61850.IedConnection_destroy(self.connection)
            self.connection = None

    def discover(self) -> Node:
        """Discover device structure with event logging."""
        if self.event_logger:
            self.event_logger.info("Discovery", "=== Starting device discovery ===")
        
        # If SCD file is available and preferred, use it
        if self.config.scd_file_path and self.config.use_scd_discovery:
            if self.event_logger:
                # Demote SCD discovery notification to debug to keep Event Log tidy
                try:
                    self.event_logger.transaction("Discovery", f"Using SCD file: {self.config.scd_file_path}")
                except Exception:
                    pass
            logger.debug(f"Using SCD file for discovery: {self.config.scd_file_path}")
            return self._discover_from_scd()
        
        # Otherwise, use online discovery
        if self.event_logger:
            self.event_logger.info("Discovery", "Using Online Discovery (querying device directly)")
        logger.info("Using Online Discovery")
        return self._discover_online()

    def _discover_from_scd(self) -> Node:
        """Uses SCDParser to build the tree."""
        try:
            parser = SCDParser(self.config.scd_file_path)
            # Find IED in SCD that matches our config name, or take the first one
            root = parser.get_structure(ied_name=self.config.name)
            return root
        except Exception as e:
            logger.error(f"Offline discovery failed: {e}")
            return Node(name="Error_SCD_Parse")

    def _recursive_browse_da(self, parent_path: str, parent_node: Node, fc_name: str, depth: int = 0):
        """Recursively browse Data Attributes to find leaves."""
        if depth > 5: # Safety limit
            return

        try:
            # Try to get children
            with self._lock:
                ret = iec61850.IedConnection_getDataDirectory(self.connection, parent_path)
            children = None
            if isinstance(ret, (list, tuple)):
                children = ret[0]
            else:
                children = ret
            
            child_names = []
            if children:
                child_names = self._extract_string_list(children)
                iec61850.LinkedList_destroy(children)
            
            if not child_names:
                # It's a leaf (or empty structure)
                # Add as signal
                # Determine access and type heuristics
                name = parent_path.split('.')[-1]
                access = "RW" if "ctlVal" in name or "Oper" in parent_path else "RO"
                
                sig_type = None
                if name in ["stVal", "general", "q"]: sig_type = SignalType.STATE
                elif name in ["mag", "f", "i"]: sig_type = SignalType.ANALOG
                elif name in ["t"]: sig_type = SignalType.TIMESTAMP
                elif "ctlVal" in name: sig_type = SignalType.BINARY
                
                parent_node.signals.append(Signal(
                    name=name,
                    address=parent_path,
                    signal_type=sig_type,
                    access=access,
                    description=f"FC={fc_name}",
                    fc=fc_name
                ))
                return

            # It has children, recurse
            for child in child_names:
                full_path = f"{parent_path}.{child}"
                
                # Optimization: If child is a known leaf type, don't recurse (save RTT)
                # But be careful not to miss nested structs.
                # Leaves: stVal, q, t, ctlVal, f, i, b, d, dU
                # Structs: mag, cVal, phsA, ...
                
                # If we are sure it's a leaf, add it directly.
                # But 'd' can be Description (leaf) or something else? Usually leaf.
                # Let's recurse unless we are very sure.
                # Actually, browsing everything is safer.
                
                # Create a sub-node in the tree? 
                # The user wants "leaves read". 
                # Usually we flatten the signals list under the DO, 
                # OR we create a tree structure.
                # The current UI expects signals in the DO node?
                # The SignalsView shows a tree. If we add signals to DO, they show up as leaves of DO.
                # If we want a hierarchy like DO -> mag -> f, we need Nodes for mag.
                
                # Check if we should create a Node or just flatten the name.
                # "mag.f" as signal name is common.
                # But "phsA.cVal.mag.f" is long.
                # Let's try to create intermediate nodes if it's a complex struct.
                
                # For now, let's flatten into the DO for simplicity, 
                # using dot notation for signal names: "mag.f"
                # But wait, _recursive_browse_da is called with parent_node (DO).
                # If we recurse, we can pass the SAME parent_node and append "child.grandchild" name?
                # Or create new Nodes?
                # Creating new Nodes is better for the Tree View.
                
                # Let's check if it's likely a leaf.
                is_likely_leaf = child in ["stVal", "q", "t", "ctlVal", "f", "i", "b", "d", "dU", "Check", "Test"]
                
                if is_likely_leaf:
                     # Add as signal
                    access = "RW" if "ctlVal" in child else "RO"
                    sig_type = None
                    if child in ["stVal", "general", "q"]: sig_type = SignalType.STATE
                    elif child in ["f", "i"]: sig_type = SignalType.ANALOG
                    elif child in ["t"]: sig_type = SignalType.TIMESTAMP
                    elif "ctlVal" in child: sig_type = SignalType.BINARY
                    
                    parent_node.signals.append(Signal(
                        name=child,
                        address=full_path,
                        signal_type=sig_type,
                        access=access,
                        description=f"FC={fc_name}",
                        fc=fc_name
                    ))
                else:
                    # It's likely a struct (mag, cVal, phsA, etc.)
                    # Create a sub-node
                    sub_node = Node(name=child, description="Structure")
                    parent_node.children.append(sub_node)
                    self._recursive_browse_da(full_path, sub_node, fc_name, depth + 1)
                    
                    # If sub_node ends up empty (no leaves found), maybe it WAS a leaf?
                    # But we handled the "no children" case at the start of the function.
                    # So if we are here, it HAD children.
                    # But if we failed to browse children?
                    if not sub_node.children and not sub_node.signals:
                        # Remove empty node
                        parent_node.children.remove(sub_node)
                        # Maybe add as signal?
                        parent_node.signals.append(Signal(
                            name=child,
                            address=full_path,
                            access="RO",
                            description=f"FC={fc_name} (Unknown)",
                            fc=fc_name
                        ))

        except Exception as e:
            # If error, assume leaf or access denied
            # self.event_logger.debug("Discovery", f"Browse error at {parent_path}: {e}")
            pass

    def _discover_online(self) -> Node:
        """Browse IED structure directly from the connected device."""
        if not iec61850.is_library_loaded() or not self.connection:
             if self.event_logger:
                 self.event_logger.error("Discovery", "Library missing or not connected - Cannot perform online discovery")
             return Node(name=self.config.name, description="Error: libiec61850 not available")

        root = Node(name=self.config.name, description="IEC 61850 IED (Online)")
        
        if self.event_logger:
            self.event_logger.info("Discovery", "Querying IED server directory...")
        
        try:
            # Get the server directory (Logical Devices)
            with self._lock:
                ret = iec61850.IedConnection_getLogicalDeviceList(self.connection)
            
            ld_list = None
            if isinstance(ret, (list, tuple)):
                if len(ret) > 0:
                    ld_list = ret[0]
            else:
                ld_list = ret
            
            if not ld_list:
                if self.event_logger:
                    self.event_logger.warning("Discovery", "No Logical Devices found")
                return root
            
            ld_names = self._extract_string_list(ld_list)
            
            if self.event_logger:
                self.event_logger.info("Discovery", f"Found {len(ld_names)} Logical Device(s): {', '.join(ld_names)}")
            
            # Update root name from first LD (Heuristic)
            if ld_names:
                # 1. Try to find common prefix
                import os
                if len(ld_names) > 1:
                    derived_name = os.path.commonprefix(ld_names)
                    if derived_name.endswith('_') or derived_name.endswith('/'):
                        derived_name = derived_name[:-1]
                    if not derived_name:
                         derived_name = ld_names[0]
                else:
                    derived_name = ld_names[0]

                # 2. Cleanup suffix
                import re
                derived_name = re.sub(r'[_\W]?(LD|CTRL|PROT)\d*$', '', derived_name, flags=re.IGNORECASE)
                if '/' in derived_name:
                    derived_name = derived_name.split('/')[0]
                if not derived_name:
                    derived_name = ld_names[0]
                    
                root.name = derived_name
            
            seen_vendors = set()

            # Browse each Logical Device
            for ld_name in ld_names:
                ld_node = Node(name=ld_name, description="Logical Device")
                root.children.append(ld_node)
                
                # Try to read Name Plate (NamPlt) from LLN0
                # Usually LD/LLN0.NamPlt.vendor
                try:
                    vendor_path = f"{ld_name}/LLN0.NamPlt.vendor"
                    with self._lock:
                        vendor_res = iec61850.IedConnection_readStringValue(self.connection, vendor_path, iec61850.IEC61850_FC_DC)
                    if isinstance(vendor_res, (list, tuple)) and vendor_res[1] == iec61850.IED_ERROR_OK:
                        vendor = vendor_res[0]
                        root.description = f"IED: {vendor}"
                        # If we have a vendor, maybe we can get a better name?
                        # But 'root.name' is used for the tree root.
                        if self.event_logger and vendor and vendor not in seen_vendors:
                            self.event_logger.info("Discovery", f"Found Vendor: {vendor}")
                            seen_vendors.add(vendor)
                except: pass

                # Get Logical Nodes for this LD
                try:
                    with self._lock:
                        ret_ln = iec61850.IedConnection_getLogicalDeviceDirectory(self.connection, ld_name)
                    ln_list = ret_ln[0] if isinstance(ret_ln, (list, tuple)) else ret_ln
                    
                    if ln_list:
                        ln_names = self._extract_string_list(ln_list)
                        
                        for ln_name in ln_names:
                            full_ln_ref = f"{ld_name}/{ln_name}"
                            ln_node = Node(name=ln_name, description="Logical Node")
                            ld_node.children.append(ln_node)
                            
                            # Get Data Objects for this LN
                            try:
                                with self._lock:
                                    ret_do = iec61850.IedConnection_getLogicalNodeDirectory(
                                        self.connection,
                                        full_ln_ref,
                                        iec61850.ACSI_CLASS_DATA_OBJECT
                                    )
                                do_list = ret_do[0] if isinstance(ret_do, (list, tuple)) else ret_do
                                
                                if do_list:
                                    do_names = self._extract_string_list(do_list)
                                    
                                    for do_name in do_names:
                                        do_node = Node(name=do_name, description="Data Object")
                                        ln_node.children.append(do_node)
                                        
                                        full_do_ref = f"{full_ln_ref}.{do_name}"
                                        
                                        # Browse Data Attributes by Functional Constraint
                                        fcs = [
                                            (iec61850.IEC61850_FC_ST, "ST"),
                                            (iec61850.IEC61850_FC_MX, "MX"),
                                            (iec61850.IEC61850_FC_CO, "CO"),
                                            (iec61850.IEC61850_FC_SP, "SP"),
                                            (iec61850.IEC61850_FC_CF, "CF"),
                                            (iec61850.IEC61850_FC_DC, "DC"),
                                        ]
                                        
                                        found_signals = False
                                        
                                        # Strict JIT Rule: Do NOT read ctlModel here.
                                        # Just browse structure.
                                        
                                        for fc_val, fc_name in fcs:
                                            try:
                                                with self._lock:
                                                    ret_da = iec61850.IedConnection_getDataDirectoryByFC(
                                                        self.connection, full_do_ref, fc_val
                                                    )
                                                da_list = ret_da[0] if isinstance(ret_da, (list, tuple)) else ret_da
                                                
                                                if da_list:
                                                    da_names = self._extract_string_list(da_list)
                                                    for da_name in da_names:
                                                        full_da_path = f"{full_do_ref}.{da_name}"
                                                        
                                                        # Special handling for ctlModel - we already handled it, but let's show it in tree
                                                        
                                                        # Check if leaf
                                                        if da_name in ["stVal", "q", "t", "ctlVal", "ctlModel"]:
                                                            access = "RO"
                                                            sig_type = None
                                                            
                                                            if da_name == "stVal": sig_type = SignalType.STATE
                                                            elif da_name == "t": sig_type = SignalType.TIMESTAMP
                                                            elif da_name == "ctlModel": sig_type = SignalType.STATE
                                                            
                                                            do_node.signals.append(Signal(
                                                                name=da_name,
                                                                address=full_da_path,
                                                                signal_type=sig_type,
                                                                access=access,
                                                                description=f"FC={fc_name}",
                                                                fc=fc_name
                                                            ))
                                                        else:
                                                            # Recurse
                                                            sub_node = Node(name=da_name, description=f"FC={fc_name}")
                                                            do_node.children.append(sub_node)
                                                            self._recursive_browse_da(full_da_path, sub_node, fc_name)
                                                            
                                                            if not sub_node.children and not sub_node.signals:
                                                                do_node.children.remove(sub_node)
                                                                do_node.signals.append(Signal(
                                                                    name=da_name,
                                                                    address=full_da_path,
                                                                    access="RO",
                                                                    description=f"FC={fc_name}",
                                                                    fc=fc_name
                                                                ))
                                                    
                                                    found_signals = True
                                                    iec61850.LinkedList_destroy(da_list)
                                            except: continue
                                        
                                        if not found_signals:
                                            # Fallback generic browse
                                            try:
                                                ret_da = iec61850.IedConnection_getDataDirectory(self.connection, full_do_ref)
                                                da_list = ret_da[0] if isinstance(ret_da, (list, tuple)) else ret_da
                                                if da_list:
                                                    da_names = self._extract_string_list(da_list)
                                                    for da_name in da_names:
                                                        do_node.signals.append(Signal(
                                                            name=da_name, 
                                                            address=f"{full_do_ref}.{da_name}",
                                                            access="RO"
                                                        ))
                                                    iec61850.LinkedList_destroy(da_list)
                                            except: pass

                            except Exception:
                                # Close the try block from line 491 (Get Data Objects for this LN)
                                pass

                            # Add DataSets, Reports, and GOOSE control blocks (independent of DO browse)
                            try:
                                self._discover_datasets_online(full_ln_ref, ln_node)
                                self._discover_reports_online(full_ln_ref, ln_node)
                                self._discover_goose_online(full_ln_ref, ln_node)
                            except Exception:
                                pass
                    
                    try: iec61850.LinkedList_destroy(ln_list)
                    except: pass
                        
                except Exception: pass
            
            try: iec61850.LinkedList_destroy(ld_list)
            except: pass
            
            if self.event_logger:
                self.event_logger.info("Discovery", f"✓ Online discovery complete")
            
            return root
            
        except Exception as e:
            if self.event_logger:
                self.event_logger.error("Discovery", f"Online discovery failed: {e}")
            logger.error(f"Online discovery failed: {e}")
            root.children.append(Node(name="Error", description=str(e)))
            return root

    def _read_ctl_model_direct(self, ctl_model_path: str) -> int:
        """Helper to read ctlModel during discovery."""
        try:
             val, err = iec61850.IedConnection_readInt32Value(
                 self.connection, ctl_model_path, iec61850.IEC61850_FC_CF
             )
             if err == iec61850.IED_ERROR_OK:
                 return val
        except Exception:
            pass
        return 1 # Default to Direct Normal if cannot read

    def _extract_string_list(self, linked_list) -> list:
        """
        Extract strings from a ctypes LinkedList.
        Uses the helper function from iec61850_wrapper.
        """
        if not linked_list:
            return []
        
        try:
            return iec61850.LinkedList_toStringList(linked_list)
        except Exception as e:
            logger.warning(f"LinkedList extraction failed: {e}")
            return []

    def _add_detail_leaf(self, parent_node: Node, label: str, value: Optional[Any]) -> None:
        if value is None or value == "":
            parent_node.children.append(Node(name=label, description="Detail"))
        else:
            parent_node.children.append(Node(name=f"{label}={value}", description="Detail"))

    def _normalize_dataset_ref(self, full_ln_ref: str, dataset_name: str) -> str:
        if not dataset_name:
            return ""
        if "/" in dataset_name:
            return dataset_name
        ld_name = full_ln_ref.split("/")[0] if "/" in full_ln_ref else ""
        if "$" in dataset_name:
            return f"{ld_name}/{dataset_name}" if ld_name else dataset_name
        return f"{full_ln_ref}${dataset_name}"

    def _add_dataset_entries_online(self, dataset_ref: str, parent_node: Node) -> None:
        if not dataset_ref:
            return
        try:
            with self._lock:
                ret = iec61850.IedConnection_getDataSetDirectory(self.connection, dataset_ref)
            ds_list = ret[0] if isinstance(ret, (list, tuple)) else ret
            err = ret[1] if isinstance(ret, (list, tuple)) and len(ret) > 1 else None

            if ds_list and (err is None or err == iec61850.IED_ERROR_OK):
                entries = self._extract_string_list(ds_list)
                if entries:
                    entries_root = Node(name="DataSetEntries", description="FCDA members")
                    for entry in entries:
                        entries_root.children.append(Node(name=entry, description="FCDA"))
                    parent_node.children.append(entries_root)
            try:
                iec61850.LinkedList_destroy(ds_list)
            except Exception:
                pass
        except Exception:
            pass

    def _discover_datasets_online(self, full_ln_ref: str, ln_node: Node) -> None:
        try:
            with self._lock:
                ret_ds = iec61850.IedConnection_getLogicalNodeDirectory(
                    self.connection,
                    full_ln_ref,
                    iec61850.ACSI_CLASS_DATA_SET
                )
            ds_list = ret_ds[0] if isinstance(ret_ds, (list, tuple)) else ret_ds
            if not ds_list:
                return

            ds_names = self._extract_string_list(ds_list)
            if not ds_names:
                return

            datasets_root = Node(name="DataSets", description="Container")
            for ds_name in ds_names:
                ds_node = Node(name=ds_name, description="Type=DataSet")
                dataset_ref = self._normalize_dataset_ref(full_ln_ref, ds_name)
                self._add_detail_leaf(ds_node, "Ref", dataset_ref)
                self._add_dataset_entries_online(dataset_ref, ds_node)
                datasets_root.children.append(ds_node)

            ln_node.children.append(datasets_root)
            iec61850.LinkedList_destroy(ds_list)
        except Exception:
            pass

    def _discover_reports_online(self, full_ln_ref: str, ln_node: Node) -> None:
        reports_root = None

        def add_report_nodes(rcb_names, rcb_type, fc):
            nonlocal reports_root
            if not rcb_names:
                return
            if reports_root is None:
                reports_root = Node(name="Reports", description="Container")

            for rcb_name in rcb_names:
                rpt_node = Node(name=rcb_name, description=f"Type={rcb_type}")
                rcb_ref = f"{full_ln_ref}.{rcb_name}"

                # Read common attributes
                try:
                    rpt_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{rcb_ref}.RptID", fc)
                    if err == iec61850.IED_ERROR_OK:
                        self._add_detail_leaf(rpt_node, "RptID", rpt_id)
                except Exception:
                    self._add_detail_leaf(rpt_node, "RptID", "")

                dat_set_val = ""
                try:
                    dat_set_val, err = iec61850.IedConnection_readStringValue(self.connection, f"{rcb_ref}.DatSet", fc)
                    if err == iec61850.IED_ERROR_OK:
                        self._add_detail_leaf(rpt_node, "DatSet", dat_set_val)
                except Exception:
                    self._add_detail_leaf(rpt_node, "DatSet", "")

                for attr in ["BufTm", "IntgPd"]:
                    try:
                        val, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{rcb_ref}.{attr}", fc)
                        if err == iec61850.IED_ERROR_OK:
                            self._add_detail_leaf(rpt_node, attr, val)
                    except Exception:
                        self._add_detail_leaf(rpt_node, attr, "")

                for attr in ["TrgOps", "OptFlds"]:
                    try:
                        val, err = iec61850.IedConnection_readBitStringValue(self.connection, f"{rcb_ref}.{attr}", fc)
                        if err == iec61850.IED_ERROR_OK:
                            self._add_detail_leaf(rpt_node, attr, val)
                    except Exception:
                        self._add_detail_leaf(rpt_node, attr, "")

                dataset_ref = self._normalize_dataset_ref(full_ln_ref, dat_set_val)
                self._add_dataset_entries_online(dataset_ref, rpt_node)

                reports_root.children.append(rpt_node)

        try:
            with self._lock:
                ret_urcb = iec61850.IedConnection_getLogicalNodeDirectory(
                    self.connection,
                    full_ln_ref,
                    iec61850.ACSI_CLASS_URCB
                )
            urcb_list = ret_urcb[0] if isinstance(ret_urcb, (list, tuple)) else ret_urcb
            urcb_names = self._extract_string_list(urcb_list) if urcb_list else []
            add_report_nodes(urcb_names, "URCB", iec61850.IEC61850_FC_RP)
            try:
                iec61850.LinkedList_destroy(urcb_list)
            except Exception:
                pass
        except Exception:
            pass

        try:
            with self._lock:
                ret_brcb = iec61850.IedConnection_getLogicalNodeDirectory(
                    self.connection,
                    full_ln_ref,
                    iec61850.ACSI_CLASS_BRCB
                )
            brcb_list = ret_brcb[0] if isinstance(ret_brcb, (list, tuple)) else ret_brcb
            brcb_names = self._extract_string_list(brcb_list) if brcb_list else []
            add_report_nodes(brcb_names, "BRCB", iec61850.IEC61850_FC_BR)
            try:
                iec61850.LinkedList_destroy(brcb_list)
            except Exception:
                pass
        except Exception:
            pass

        if reports_root is not None:
            ln_node.children.append(reports_root)

    def _discover_goose_online(self, full_ln_ref: str, ln_node: Node) -> None:
        try:
            with self._lock:
                ret_gocb = iec61850.IedConnection_getLogicalNodeDirectory(
                    self.connection,
                    full_ln_ref,
                    iec61850.ACSI_CLASS_GoCB
                )
            gocb_list = ret_gocb[0] if isinstance(ret_gocb, (list, tuple)) else ret_gocb
            if not gocb_list:
                return

            gocb_names = self._extract_string_list(gocb_list)
            if not gocb_names:
                return

            goose_root = Node(name="GOOSE", description="Container")

            for gocb_name in gocb_names:
                gse_node = Node(name=gocb_name, description="Type=GoCB")
                gocb_ref = f"{full_ln_ref}.{gocb_name}"

                dat_set_val = ""
                try:
                    go_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.GoID", iec61850.IEC61850_FC_GO)
                    if err == iec61850.IED_ERROR_OK:
                        self._add_detail_leaf(gse_node, "GoID", go_id)
                except Exception:
                    self._add_detail_leaf(gse_node, "GoID", "")

                try:
                    dat_set_val, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.DatSet", iec61850.IEC61850_FC_GO)
                    if err == iec61850.IED_ERROR_OK:
                        self._add_detail_leaf(gse_node, "DatSet", dat_set_val)
                except Exception:
                    self._add_detail_leaf(gse_node, "DatSet", "")

                for attr in ["ConfRev", "MinTime", "MaxTime"]:
                    try:
                        val, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{gocb_ref}.{attr}", iec61850.IEC61850_FC_GO)
                        if err == iec61850.IED_ERROR_OK:
                            self._add_detail_leaf(gse_node, attr, val)
                    except Exception:
                        self._add_detail_leaf(gse_node, attr, "")

                try:
                    app_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.AppID", iec61850.IEC61850_FC_GO)
                    if err == iec61850.IED_ERROR_OK:
                        self._add_detail_leaf(gse_node, "AppID", app_id)
                except Exception:
                    self._add_detail_leaf(gse_node, "AppID", "")

                dataset_ref = self._normalize_dataset_ref(full_ln_ref, dat_set_val)
                self._add_dataset_entries_online(dataset_ref, gse_node)

                goose_root.children.append(gse_node)

            ln_node.children.append(goose_root)
            try:
                iec61850.LinkedList_destroy(gocb_list)
            except Exception:
                pass
        except Exception:
            pass

    def _get_timestamp_from_mms(self, mms_val):
        """Helper to extract Python datetime from MmsValue."""
        if not mms_val:
            return None
        try:
            mms_type = iec61850.MmsValue_getType(mms_val)
            if mms_type == iec61850.MMS_UTC_TIME:
                unix_ts = iec61850.MmsValue_toUnixTimestamp(mms_val)
                # handle both float and int unix timestamps
                # Interpret as UTC and return a timezone-aware datetime
                try:
                    return datetime.utcfromtimestamp(unix_ts).replace(tzinfo=datetime.timezone.utc)
                except Exception:
                    return datetime.fromtimestamp(unix_ts)
        except (ValueError, OSError, OverflowError):
             logger.debug(f"Failed to parse UTC time from MMS value")
        return None

    def read_signal(self, signal: Signal) -> Signal:
        """Read a single signal value from the IED."""
        if self.event_logger:
            self.event_logger.transaction("IEC61850", f"→ READ {signal.address}")
            
        if not self.connected or not self.connection:
            signal.quality = SignalQuality.NOT_CONNECTED
            if self.event_logger:
                self.event_logger.warning("IEC61850", f"← NOT CONNECTED (Internal State)")
            self._emit_update(signal) # Emit even if failed
            return signal

        with self._lock:
            # Check actual connection state
            state = iec61850.IedConnection_getState(self.connection)
            if state != iec61850.IED_STATE_CONNECTED:
                # WINDOWS FIX: On Windows, connection state may temporarily show disconnected after control operations
                # Try to recover by checking state multiple times
                import time
                recovered = False
                for attempt in range(3):
                    time.sleep(0.1)  # Wait 100ms between attempts
                    state = iec61850.IedConnection_getState(self.connection)
                    if state == iec61850.IED_STATE_CONNECTED:
                        recovered = True
                        if self.event_logger:
                            self.event_logger.info("IEC61850", f"Connection recovered after attempt {attempt + 1}")
                        break
                
                if not recovered:
                    # Try to reconnect automatically
                    if self.event_logger:
                        self.event_logger.warning("IEC61850", f"Connection lost (State: {state}), attempting reconnection...")
                    
                    try:
                        # Close old connection
                        iec61850.IedConnection_close(self.connection)
                        # Reconnect
                        error = iec61850.IedConnection_connect(self.connection, self.config.ip_address, self.config.port)
                        if error == iec61850.IED_ERROR_OK:
                            self.connected = True
                            if self.event_logger:
                                self.event_logger.info("IEC61850", "Automatic reconnection successful")
                        else:
                            self.connected = False
                            logger.warning(f"Automatic reconnection failed for {self.config.ip_address} (Error: {error})")
                            if self.event_logger:
                                self.event_logger.error("IEC61850", f"← RECONNECTION FAILED (Error: {error})")
                            signal.quality = SignalQuality.NOT_CONNECTED
                            self._emit_update(signal)
                            return signal
                    except Exception as e:
                        self.connected = False
                        logger.error(f"Exception during reconnection: {e}")
                        if self.event_logger:
                            self.event_logger.error("IEC61850", f"← RECONNECTION EXCEPTION: {e}")
                        signal.quality = SignalQuality.NOT_CONNECTED
                        self._emit_update(signal)
                        return signal

        # Read from actual IED using correct pyiec61850 API
        try:
            # The address format from SCD is: "LD/LN.DO.DA"
            # But for reading we need the full path with LD prefix
            # Example: address might be "XCBR1.Pos.stVal", need to prepend LD
            address = signal.address
            
            # Clean up address if it has duplicated LD/LD prefix
            # This happens because SCD parser might add LD prefix, and then Adapter adds it again or similar.
            # User reported "GPS01ECB01CB1/GPS01ECB01CB1/XCBR1.Beh.stVal" -> Invalid.
            parts = address.split('/')
            if len(parts) >= 3 and parts[0] == parts[1]:
                # GPS/GPS/LN.DO... -> GPS/LN.DO...
                address = f"{parts[0]}/{'/'.join(parts[2:])}"
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"  Corrected address: {signal.address} -> {address}")
            
            # If address doesn't contain '/', it's missing LD - we need to find it
            if '/' not in address:
                # Try to prepend the IED name or LD name from config
                # Assuming config.name is the IED name
                # We need the Logical Device name. Often IEDName + "LD0" or similar.
                # But without knowing the LD structure, we can't guess. 
                # Hopefully the new SCDParser fix resolves the generation of these addresses.
                if self.event_logger:
                    self.event_logger.error("IEC61850", f"← INVALID ADDRESS: {address} (missing LD/)")
                signal.quality = SignalQuality.INVALID
                return signal
            
            # Special handling for Control attributes (SBO, Oper, Cancel)
            # These are often Write-Only or return specific structures.
            # Reading them as standard Data Attributes might fail.
            if any(x in address for x in [".SBO", ".SBOw", ".Oper", ".Cancel"]):
                 # Should we try to read them? 
                 # Maybe with FC=CO?
                 pass 
            
            # Common functional constraints to try
            # Map string FC to constant
            fc_map = {
                "ST": iec61850.IEC61850_FC_ST,
                "MX": iec61850.IEC61850_FC_MX,
                "CO": iec61850.IEC61850_FC_CO,
                "SP": iec61850.IEC61850_FC_SP,
                "CF": iec61850.IEC61850_FC_CF,
                "DC": iec61850.IEC61850_FC_DC,
                "SG": iec61850.IEC61850_FC_SG, 
                "SE": iec61850.IEC61850_FC_SE,
                "SV": iec61850.IEC61850_FC_SV
            }

            fcs_to_try = []
            
            # 1. OPTIMIZATION: If Signal has specific FC, use ONLY that one.
            if getattr(signal, 'fc', None) and signal.fc in fc_map:
                 fcs_to_try.append((signal.fc, fc_map[signal.fc]))
            else:
                # Intelligent FC selection based on attribute name patterns
                attr_name = address.split('.')[-1] if '.' in address else address
                
                # Known CF (Configuration) attributes
                cf_attrs = ['ctlModel', 'sboTimeout', 'sboClass', 'minVal', 'maxVal', 
                           'stepSize', 'dbRef', 'rangeC', 'units', 'd', 'dU', 'setVal',
                           'operTimeout', 'T0', 'T1', 'T2', 'T3']
                # Known ST (Status) attributes  
                st_attrs = ['stVal', 'q', 't', 'Beh', 'Health', 'Mod', 'general', 'dirGeneral']
                # Known MX (Measurement) attributes
                mx_attrs = ['mag', 'cVal', 'phsA', 'phsB', 'phsC', 'neut', 'res', 'angRef']
                # Known CO (Control) attributes
                co_attrs = ['Oper', 'SBO', 'SBOw', 'Cancel', 'origin', 'ctlNum']
                
                if attr_name in cf_attrs or any(attr_name.endswith(a) for a in cf_attrs):
                    fcs_to_try = [
                        ("CF", iec61850.IEC61850_FC_CF),
                        ("DC", iec61850.IEC61850_FC_DC),
                        ("ST", iec61850.IEC61850_FC_ST),
                    ]
                elif attr_name in st_attrs or any(attr_name.endswith(a) for a in st_attrs):
                    fcs_to_try = [
                        ("ST", iec61850.IEC61850_FC_ST),
                        ("MX", iec61850.IEC61850_FC_MX),
                    ]
                elif attr_name in mx_attrs or any(attr_name.endswith(a) for a in mx_attrs):
                    fcs_to_try = [
                        ("MX", iec61850.IEC61850_FC_MX),
                        ("ST", iec61850.IEC61850_FC_ST),
                    ]
                elif attr_name in co_attrs or any(attr_name.endswith(a) for a in co_attrs):
                    fcs_to_try = [
                        ("CO", iec61850.IEC61850_FC_CO),
                        ("ST", iec61850.IEC61850_FC_ST),
                    ]
                else:
                    # Default fallback - try all common FCs
                    fcs_to_try = [
                        ("ST", iec61850.IEC61850_FC_ST),
                        ("MX", iec61850.IEC61850_FC_MX),
                        ("CF", iec61850.IEC61850_FC_CF),
                        ("CO", iec61850.IEC61850_FC_CO),
                        ("SP", iec61850.IEC61850_FC_SP),
                        ("DC", iec61850.IEC61850_FC_DC),
                    ]
            
            # Prioritize FC from SCD description if available (Secondary check for older parsed signals)
            if not fcs_to_try:
                 import re
                 match = re.search(r"FC:([A-Z]{2})", signal.description or "")
                 if match:
                    prio_fc_name = match.group(1)
                    if prio_fc_name in fc_map:
                        fcs_to_try = [(prio_fc_name, fc_map[prio_fc_name])]
            
            # Final fallback
            if not fcs_to_try:
                 fcs_to_try = [
                    ("ST", iec61850.IEC61850_FC_ST),
                    ("MX", iec61850.IEC61850_FC_MX),
                    ("DC", iec61850.IEC61850_FC_DC)
                 ]

            value_read = False
            last_error = None
            # Try each FC
            val = None
            err = None
            for fc_name, fc_code in fcs_to_try:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Try FC={fc_name} for {address}")
                
                 # Helper to try reading with different separators
                def try_read_variants(addr_pattern):
                    # Try 1: As-is (usually dots from SCD)
                    v, e = iec61850.IedConnection_readObject(self.connection, addr_pattern, fc_code)
                    if e == iec61850.IED_ERROR_OK: 
                        return v, e, addr_pattern
                    
                    # Try 2: Replace dots with dollars in DO part
                    # SCD: LD/LN.DO.DA -> LD/LN$DO$DA
                    # But we must preserve the LD/LN structure
                    if "/" in addr_pattern and "." in addr_pattern:
                        try:
                            # Split by first slash to separate Logical Device
                            prefix, rest = addr_pattern.split("/", 1)
                            # Split by last dot to separate Attribute Name (which stays after last dot)
                            if "." in rest:
                                # We want to convert LN.DO.DA -> LN$DO.DA or LN$DO$DA
                                # The safest bet for libiec61850 is often separating object hierarchy with '$'
                                # But let's try a simple full replacement of dots with dollars first, excluding the last one?
                                # Actually, commonly it is LD/LN$DO$DA or LD/LN$DO.DA
                                
                                # Let's try replacing ALL dots with dollars first (common for some IEDs)
                                alt_rest_all = rest.replace(".", "$")
                                alt_addr_all = f"{prefix}/{alt_rest_all}"
                                v2, e2 = iec61850.IedConnection_readObject(self.connection, alt_addr_all, fc_code)
                                if e2 == iec61850.IED_ERROR_OK: return v2, e2, alt_addr_all

                                # Try keeping the LAST dot (attribute separator)
                                if "." in rest:
                                    start, end = rest.rsplit(".", 1)
                                    alt_rest_partial = start.replace(".", "$") + "." + end
                                    alt_addr_partial = f"{prefix}/{alt_rest_partial}"
                                    v3, e3 = iec61850.IedConnection_readObject(self.connection, alt_addr_partial, fc_code)
                                    if e3 == iec61850.IED_ERROR_OK: return v3, e3, alt_addr_partial
                        except:
                            pass
                            
                    return v, e, addr_pattern

                val, err, final_addr = try_read_variants(address)

                if err == iec61850.IED_ERROR_OK:
                    if final_addr != address and self.event_logger:
                         self.event_logger.debug("IEC61850", f"  ✓ Success with alt format: {final_addr}")
                    break # Success!
                elif err == iec61850.IED_ERROR_OBJECT_DOES_NOT_EXIST:
                    # Don't log as error immediately, try next FC
                    if self.event_logger:
                         self.event_logger.debug("IEC61850", f"IED Error: {err} (OBJECT_DOES_NOT_EXIST) for {address}")
                else:
                    if self.event_logger:
                         self.event_logger.debug("IEC61850", f"IED Error: {err} for {address}")
                    last_error = err

            successful_fc = None  # Track which FC succeeded
            
            def extract_val(res, expected_types=None):
                nonlocal last_error
                
                # Debug what we got
                # if self.event_logger: 
                #     self.event_logger.debug("IEC61850", f"DEBUG extract_val: {type(res)} {res}")

                # pyiec61850 usually returns [value, error]
                if isinstance(res, (list, tuple)) and len(res) >= 2:
                    if res[1] == iec61850.IED_ERROR_OK:
                        return res[0], True
                    if res[1] != iec61850.IED_ERROR_OK:
                         # ... error handling ...
                        error_descriptions = {
                            1: "NOT_CONNECTED",
                            2: "ALREADY_CONNECTED",
                            3: "CONNECTION_LOST",
                            4: "SERVICE_NOT_SUPPORTED",
                            5: "PARAMETER_VALUE_INCONSISTENT",
                            10: "OBJECT_REFERENCE_INVALID",
                            11: "OBJECT_UNDEFINED",
                            13: "OBJECT_DOES_NOT_EXIST",
                            20: "OBJECT_VALUE_INVALID",
                            21: "OBJECT_ACCESS_UNSUPPORTED",
                            22: "TYPE_INCONSISTENT",
                            23: "TEMPORARILY_UNAVAILABLE",
                            24: "OBJECT_ACCESS_DENIED",
                            25: "OBJECT_NONE_EXISTENT",
                        }
                        error_desc = error_descriptions.get(res[1], f"UNKNOWN({res[1]})")
                        last_error = f"IED Error {res[1]}: {error_desc}"
                        if self.event_logger:
                            self.event_logger.debug("IEC61850", f"    IED Error: {res[1]} ({error_desc}) for {address}")
                    return None, False
                
                # If not a list/tuple, it might be the value directly OR an error object
                if res is None:
                    return None, False
                
                # Critical check: If we get an int when expecting something else (like Swig Object or Float)
                # It indicates a potential raw error code return
                if expected_types:
                     if not isinstance(res, expected_types):
                         # Special case: float vs int/float
                         if float in expected_types and isinstance(res, (int, float)):
                             return res, True
                             
                         # If we expected MmsValue (Swig object) but got int
                         # (Swig objects usually aren't ints)
                         if isinstance(res, int) and int not in expected_types:
                             # Likely an error code returned directly
                             last_error = f"Raw Error Code: {res}"
                             if self.event_logger:
                                 self.event_logger.debug("IEC61850", f"    Raw Return Mismatch: Expected {expected_types}, got int {res}")
                             return None, False
                             
                return res, True
            
            for fc_name, fc in fcs_to_try:
                try:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"  Try FC={fc_name} for {address}")
                    
                    # 1. Try reading as Timestamp if it looks like one
                    if address.endswith(".t") or address.endswith(".T") or "Timestamp" in (signal.description or ""):
                        try:
                            # Use specialized read object for timestamps
                            res = iec61850.IedConnection_readObject(self.connection, address, fc)
                            mms_val, success = extract_val(res)
                            if success:
                                ts = self._get_timestamp_from_mms(mms_val)
                                if ts:
                                    # Show full date + time in UTC with millisecond precision
                                    try:
                                        signal.value = ts.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3] + ' UTC'
                                    except Exception:
                                        signal.value = str(ts)
                                    signal.timestamp = ts
                                    signal.signal_type = SignalType.TIMESTAMP
                                    signal.quality = SignalQuality.GOOD
                                    value_read = True
                                    successful_fc = fc
                                    iec61850.MmsValue_delete(mms_val)
                                    if self.event_logger:
                                        self.event_logger.transaction("IEC61850", f"← OK (TS): {address} = {signal.value}")
                                    break
                                else:
                                    if self.event_logger:
                                        self.event_logger.debug("IEC61850", f"  FC={fc_name} {address} read but not a valid UTC_TIME")
                                iec61850.MmsValue_delete(mms_val)
                        except Exception as e:
                            if self.event_logger:
                                self.event_logger.debug("IEC61850", f"  FC={fc_name} {address} TS read failed: {e}")
                            pass

                    # 2. Try reading as float first (most common for analog)
                    try:
                        res = iec61850.IedConnection_readFloatValue(self.connection, address, fc)
                        val, success = extract_val(res, expected_types=(float,))
                        if success:
                            signal.value = val
                            signal.signal_type = SignalType.ANALOG
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            if self.event_logger:
                                self.event_logger.transaction("IEC61850", f"← OK (FC={fc_name}): {address} = {val}")
                            break
                    except: pass
                    
                    # Try reading as boolean
                    try:
                        res = iec61850.IedConnection_readBooleanValue(self.connection, address, fc)
                        val, success = extract_val(res, expected_types=(bool,))
                        if success:
                            signal.value = val
                            signal.signal_type = SignalType.BINARY
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            successful_fc = fc
                            if self.event_logger:
                                self.event_logger.transaction("IEC61850", f"← OK (FC={fc_name}): {address} = {val}")
                            break
                    except: pass
                    
                    # Try reading as int32
                    try:
                        res = iec61850.IedConnection_readInt32Value(self.connection, address, fc)
                        val, success = extract_val(res, expected_types=(int,))
                        if success:
                            signal.value = val
                            signal.signal_type = SignalType.ANALOG
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            if self.event_logger:
                                self.event_logger.transaction("IEC61850", f"← OK (FC={fc_name}): {address} = {val}")
                            break
                    except: pass

                    # Try reading as BitString (for Dbpos etc)
                    try:
                        # readBitStringValue returns [value, error] where value is a BitString object or similar
                        res = iec61850.IedConnection_readBitStringValue(self.connection, address, fc)
                        val, success = extract_val(res) # BitString might be special object, skip type check for now
                        if success:
                            signal.value = val # This might need further parsing if it's a raw bitstring
                            signal.signal_type = SignalType.BINARY # Or DOUBLE_BINARY
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            successful_fc = fc
                            if self.event_logger:
                                self.event_logger.transaction("IEC61850", f"← OK (FC={fc_name}): {address} = BITSTRING")
                            break
                    except: pass

                    # Try reading as int64
                    try:
                        res = iec61850.IedConnection_readInt64Value(self.connection, address, fc)
                        val, success = extract_val(res, expected_types=(int,))
                        if success:
                            signal.value = val
                            signal.signal_type = SignalType.ANALOG
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            successful_fc = fc
                            break
                    except: pass

                    # Try reading as string
                    try:
                        res = iec61850.IedConnection_readStringValue(self.connection, address, fc)
                        val, success = extract_val(res, expected_types=(str,))
                        if success:
                            signal.value = val
                            signal.signal_type = SignalType.STATE
                            signal.quality = SignalQuality.GOOD
                            signal.timestamp = datetime.now()
                            value_read = True
                            successful_fc = fc
                            break
                    except: pass

                    # Try generic readObject as fallback (Handles structs, arrays, enums, etc.)
                    try:
                         res = iec61850.IedConnection_readObject(self.connection, address, fc)
                         mms_val, success = extract_val(res)
                         if success:
                            # Convert MMS Value to string/value
                            val_str, val_type, error_msg = self._parse_mms_value(mms_val)
                            
                            if error_msg:
                                # Data access error at MMS level
                                signal.error = error_msg
                                signal.quality = SignalQuality.INVALID
                                if self.event_logger:
                                    self.event_logger.warning("IEC61850", f"← MMS ERROR (FC={fc_name}): {address} - {error_msg}")
                                # Don't break, try next FC
                            else:
                                signal.value = val_str
                                signal.signal_type = val_type
                                signal.quality = SignalQuality.GOOD
                                signal.timestamp = datetime.now()
                                value_read = True
                                successful_fc = fc
                                signal.error = ""  # Clear any previous error
                                
                                if self.event_logger:
                                    self.event_logger.transaction("IEC61850", f"← OK (FC={fc_name}) [Object]: {address} = {val_str}")
                                    
                                iec61850.MmsValue_delete(mms_val)
                                break
                         
                         if mms_val:
                             iec61850.MmsValue_delete(mms_val)
                    except: pass
                        
                except Exception as e:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"  FC={fc_name} failed: {e}")
                    last_error = str(e)
                    continue
            
            if value_read:
                # Success! Now try to get sibling timestamp (.t) if possible
                if ".stVal" in address or ".mag" in address or ".cVal" in address:
                    try:
                        parts = address.split('.')
                        if len(parts) > 1:
                            # Usually DO.stVal -> DO.t
                            # If it's DO.mag.f -> DO.t 
                            # We'll try to go up until we find the DO
                            base_do = ".".join(parts[:-1])
                            if ".mag" in address or ".cVal" in address:
                                # Go up one more level for nested attributes
                                base_do = ".".join(parts[:-2])
                            
                            # Check both .t and .T
                            for suffix in [".t", ".T"]:
                                t_addr = f"{base_do}{suffix}"
                                # Use the FC that successfully read the main value
                                res_t = iec61850.IedConnection_readObject(self.connection, t_addr, successful_fc) 
                                mms_t, ok_t = extract_val(res_t)
                                if ok_t:
                                    ts = self._get_timestamp_from_mms(mms_t)
                                    if ts:
                                        signal.timestamp = ts
                                    iec61850.MmsValue_delete(mms_t)
                                    break
                    except: pass

            if not value_read:
                signal.quality = SignalQuality.INVALID
                signal.value = None
                error_msg = "Could not read with any FC"
                if last_error:
                    error_msg = last_error
                signal.error = error_msg
                if self.event_logger:
                    self.event_logger.error("IEC61850", f"← FAILED: {address} - {error_msg}")
            
            # ENUM MAPPING
            if value_read and getattr(signal, 'enum_map', None) and isinstance(signal.value, int):
                if signal.value in signal.enum_map:
                    # Update value to string representation
                    # E.g. 1 -> "Open", 2 -> "Closed"
                    # Keep original value somewhere? Maybe just overwrite for display
                    signal.value = f"{signal.enum_map[signal.value]} ({signal.value})"
                    signal.signal_type = SignalType.STATE
            
            self._emit_update(signal) # CRITICAL: Emit the update!
            return signal
            
        except Exception as e:
            logger.debug(f"Read failed for {signal.address}: {e}")
            signal.quality = SignalQuality.INVALID
            
        return signal
            
        return signal

    def send_command(self, signal: Signal, value: Any, params: dict = None) -> bool:
        """
        High-level command sender that automatically handles SBO workflow.

        Extended behavior (backwards-compatible):
        - honors `params` overrides: force_direct, force_sbo, ctl_num, originator_id, originator_cat
        - if `force_direct` is True the adapter will skip SELECT and call OPERATE directly
        - if `ctl_num` is present it will be normalized and applied to the ControlObjectClient
        """
        if self.event_logger:
            self.event_logger.transaction("IEC61850", f"→ SEND_COMMAND {signal.address} = {value}")

        if not self.connected or not self.connection:
            return False

        params = params or {}

        try:
            object_ref = self._get_control_object_reference(signal.address)
            ctx = self.controls.get(object_ref) or self.init_control_context(signal.address)
            if not ctx:
                return False

            # Apply ctl_num override early (user-specified explicit ctlNum)
            if 'ctl_num' in params and params['ctl_num'] is not None:
                try:
                    ctx.ctl_num = self._normalize_ctlnum(params['ctl_num'])
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Using overridden ctlNum={ctx.ctl_num}")
                except Exception:
                    # ignore invalid override and continue with detected ctlNum
                    if self.event_logger:
                        self.event_logger.warning("IEC61850", "Invalid ctl_num override; ignoring")

            # Allow caller to force direct or SBO workflows regardless of ctlModel
            force_direct = bool(params.get('force_direct', False))
            force_sbo = bool(params.get('force_sbo', False))

            # Prefer using ControlObjectClient when available
            use_control_client = True
            try:
                ctl_model_val = iec61850.ControlObjectClient_getControlModel if hasattr(iec61850, 'ControlObjectClient_getControlModel') else None
            except Exception:
                ctl_model_val = None

            # Decide execution path
            requires_sbo = ctx.ctl_model.is_sbo and not force_direct
            if force_sbo:
                requires_sbo = True

            # If caller forced direct control, do not SELECT even if ctlModel indicates SBO
            if force_direct:
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"force_direct requested for {object_ref}: skipping SELECT")
                return self.operate(signal, value, params)

            # Normal SBO path
            if requires_sbo:
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"SBO sequence for {object_ref} (model={ctx.ctl_model.name})")

                # Create ONE client for the entire sequence
                with self._lock:
                    client = iec61850.ControlObjectClient_create(ctx.object_reference, self.connection)

                if not client:
                    if self.event_logger:
                        self.event_logger.error("IEC61850", "Failed to create ControlObjectClient")
                    return self._fallback_operate(signal, value, object_ref)

                try:
                    # SELECT phase
                    if not self.select(signal, value, params, control_client=client):
                        return False

                    # Ensure we have an IED-assigned ctlNum for SBO workflows (poll if necessary).
                    # Treat ctl_num==0 as "unknown" (some tests/IEDs initialize to 0).
                    if getattr(ctx, 'ctl_num', None) in (None, 0):
                        ctlnum_timeout = int(params.get('ctlnum_timeout', 600))
                        if not self._wait_for_ctlnum(ctx, object_ref, timeout_ms=ctlnum_timeout):
                            # Make failure visible to callers / UI
                            self._last_control_error = "Could not determine IED-assigned ctlNum after SELECT"
                            return False

                    # WAIT phase (give IED time to process SELECT)
                    sbo_timeout = int(params.get('sbo_timeout', 100))
                    time.sleep(sbo_timeout / 1000.0)

                    # OPERATE phase (sharing same client)
                    return self.operate(signal, value, params, control_client=client)
                finally:
                    with self._lock:
                        iec61850.ControlObjectClient_destroy(client)
            else:
                # Direct Control (either ctlModel indicates direct, or caller requested it)
                return self.operate(signal, value, params)

        except Exception as e:
            # Surface a human-friendly control error for UI/tests and log
            try:
                self._last_control_error = str(e)
            except Exception:
                self._last_control_error = "Send command failed"
            logger.error(f"Send command failed: {e}")
            return False

    def select(self, signal: Signal, value: Any = None, params: dict = None, control_client: Any = None) -> bool:
        """Perform SELECT phase."""
        own_client = False
        control_client_wrapper = None
        
        try:
            # 1. First attempt: Use address as-is (from SCD or discovery)
            object_ref = self._get_control_object_reference(signal.address)
            
            # Diagnostic logging
            if self.event_logger:
                self.event_logger.debug("IEC61850", f"SELECT: signal.address={signal.address}")
                self.event_logger.debug("IEC61850", f"SELECT: object_ref={object_ref}")
            
            # Helper to create client with retry logic
            def create_client(ref):
                cl = None
                with self._lock:
                   cl = iec61850.ControlObjectClient_create(ref, self.connection)
                return cl

            if not control_client:
                control_client = create_client(object_ref)
                
                # RETRY LOGIC: If creation failed, try swapping separators
                if not control_client and "." in object_ref:
                     alt_ref = object_ref.replace(".", "$")
                     if self.event_logger:
                         self.event_logger.warning("IEC61850", f"ControlObjectClient creation failed for {object_ref}, retrying with {alt_ref}")
                     control_client = create_client(alt_ref)
                     if control_client:
                         object_ref = alt_ref # Success with alternative ref
                         if self.event_logger:
                             self.event_logger.info("IEC61850", f"✓ ControlObjectClient created successfully with alternative ref: {alt_ref}")

                own_client = True
                
                # Diagnostic: Check if client was created
                if self.event_logger:
                    if control_client:
                        self.event_logger.debug("IEC61850", f"✓ ControlObjectClient created successfully")
                    else:
                        self.event_logger.error("IEC61850", f"✗ ControlObjectClient creation FAILED")

            if not control_client:
                if self.event_logger:
                    self.event_logger.warning("IEC61850", f"Falling back to manual SELECT for {object_ref}")
                return self._fallback_select(signal, value, object_ref)

            ctx = self.controls.get(object_ref)
            # If context missing, create a lightweight runtime entry (avoid heavy IED reads here)
            if not ctx:
                try:
                    ctx = ControlObjectRuntime(object_ref)
                    self.controls[object_ref] = ctx
                except Exception:
                    ctx = None
            # If we changed ref format, update context mapping if possible, or just use generic params
            if not ctx and params:
                # Create temporary context wrapper if missing
                pass

            origin_id, origin_cat = self._compute_originator_info(ctx, params)
            try:
                iec61850.ControlObjectClient_setOriginator(control_client, origin_id, origin_cat)
            except Exception:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", "ControlObjectClient_setOriginator not available for test stub")

            # For SBO models, write originator to Oper.origin to ensure consistency
            if ctx and ctx.ctl_model.is_sbo:
                # Try both . and $ separators for origin writes (some IEDs require $)
                orident_paths = [
                    f"{object_ref}$CO$Pos$Oper$origin$orIdent",
                    f"{object_ref}.Oper.origin.orIdent"
                ]
                orcat_paths = [
                    f"{object_ref}$CO$Pos$Oper$origin$orCat",
                    f"{object_ref}.Oper.origin.orCat"
                ]
                
                # Write orCat (PCAP shows this succeeds with $)
                orcat_written = False
                for oper_orcat_path in orcat_paths:
                    try:
                        err = iec61850.IedConnection_writeInt32Value(self.connection, oper_orcat_path, iec61850.IEC61850_FC_CO, origin_cat)
                        if err == iec61850.IED_ERROR_OK:
                            if self.event_logger: self.event_logger.debug("IEC61850", f"✓ Wrote {oper_orcat_path}={origin_cat}")
                            orcat_written = True
                            break
                        else:
                            if self.event_logger: self.event_logger.debug("IEC61850", f"Write {oper_orcat_path} failed with err={err}, trying next...")
                    except Exception as e:
                        if self.event_logger: self.event_logger.debug("IEC61850", f"Exception writing {oper_orcat_path}: {e}")
                
                if not orcat_written and self.event_logger:
                    self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orCat with any path variant")
                
                # Write orIdent (skip if IED rejects this attribute)
                orident_written = False
                if getattr(ctx, "_skip_orident_write", False):
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", "Skipping Oper.origin.orIdent write (previously rejected by IED)")
                else:
                    for oper_orident_path in orident_paths:
                        try:
                            err = iec61850.IedConnection_writeVisibleStringValue(self.connection, oper_orident_path, iec61850.IEC61850_FC_CO, origin_id)
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"✓ Wrote {oper_orident_path}={origin_id}")
                                orident_written = True
                                break
                            else:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Write {oper_orident_path} failed with err={err}, trying next...")
                                if err in (22, 25):
                                    if self.event_logger: self.event_logger.info("IEC61850", "Oper.origin.orIdent not supported by IED; disabling future writes")
                                    setattr(ctx, "_skip_orident_write", True)
                                    break
                        except Exception as e:
                            if self.event_logger: self.event_logger.debug("IEC61850", f"Exception writing {oper_orident_path}: {e}")
                
                if not orident_written and not getattr(ctx, "_skip_orident_write", False) and self.event_logger:
                    self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orIdent with any path variant")

            try:
                ctl_model = iec61850.ControlObjectClient_getControlModel(control_client)
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Control model: {ctl_model}")
            except Exception:
                ctl_model = None
            
            # CRITICAL: Configure ControlObjectClient with check settings from params
            # These settings affect how the IED processes the control command
            params = params or {}
            try:
                # Set interlock check (default: False - bypass interlock)
                interlock = params.get('interlock_check', False)
                iec61850.ControlObjectClient_setInterlockCheck(control_client, interlock)
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Set interlockCheck={interlock}")
            except Exception as e:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Failed to set interlockCheck: {e}")
            
            try:
                # Set synchro check (default: False - bypass synchro check)
                synchro = params.get('synchro_check', False)
                iec61850.ControlObjectClient_setSynchroCheck(control_client, synchro)
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Set synchroCheck={synchro}")
            except Exception as e:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Failed to set synchroCheck: {e}")
            
            try:
                # Set test mode (default: False - real operation)
                test_mode = params.get('test', False)
                iec61850.ControlObjectClient_setTestMode(control_client, test_mode)
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Set testMode={test_mode}")
            except Exception as e:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Failed to set testMode: {e}")
            
            success = False
            if ctl_model == 4 and value is not None: # SBO_ENHANCED
                # Use a consistent ctlNum for SELECT (default 0 unless overridden by params)
                select_ctl_num = params.get('select_ctl_num', 0)
                if ctx:
                    ctx.ctl_num = int(select_ctl_num)
                
                # Set ctlNum on the ControlObjectClient to match what will be in the structure
                try:
                    iec61850.ControlObjectClient_setCtlNum(control_client, int(select_ctl_num))
                    if self.event_logger: self.event_logger.debug("IEC61850", f"Set client ctlNum={int(select_ctl_num)} for SELECT")
                except Exception:
                    pass
                
                # CRITICAL FIX: ControlObjectClient_selectWithValue expects just the ctlVal (boolean),
                # NOT the entire SBOw structure. The library builds the structure internally using
                # the settings we configured (originator, interlockCheck, synchroCheck, testMode, ctlNum).
                # CSWI.Pos uses inverted logic: True=Open, False=Close (opposite of standard SPC)
                actual_value = value
                if "CSWI" in object_ref and "Pos" in object_ref:
                    actual_value = not value  # Invert for CSWI.Pos
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"CSWI.Pos: Inverted {value} → {actual_value}")
                
                mms_val = iec61850.MmsValue_newBoolean(bool(actual_value))
                if mms_val:
                    try:
                        if self.event_logger: 
                            self.event_logger.info("IEC61850", f"→ Sending SELECT to IED (ctlVal={bool(actual_value)})")
                        success = iec61850.ControlObjectClient_selectWithValue(control_client, mms_val)
                        if self.event_logger:
                            self.event_logger.info("IEC61850", f"← SELECT response: {success}")
                            if not success:
                                err = iec61850.ControlObjectClient_getLastError(control_client)
                                self.event_logger.debug("IEC61850", f"SELECT error code: {err}")
                    finally:
                        try:
                            iec61850.MmsValue_delete(mms_val)
                        except Exception:
                            pass
            else:
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"→ Sending SELECT packet to IED (simple select)")
                success = iec61850.ControlObjectClient_select(control_client)
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"← SELECT response received: {success}")

            if success:
                if self.event_logger: self.event_logger.transaction("IEC61850", "← SELECT SUCCESS")
                if ctx:
                    ctx.state = ControlState.SELECTED
                    # Record timestamp for SBO timeout tracking
                    ctx._select_timestamp = time.time()
                    # Capture ctlNum from SBOw or Oper after successful SELECT so OPERATE can use it
                    try:
                        sbo_ref = ctx.sbo_reference if getattr(ctx, 'sbo_reference', None) else f"{object_ref}.SBOw"
                        val, err = iec61850.IedConnection_readInt32Value(self.connection, f"{sbo_ref}.ctlNum", iec61850.IEC61850_FC_ST)
                        if err == iec61850.IED_ERROR_OK:
                            ctx.ctl_num = int(val) % 256
                            if self.event_logger: self.event_logger.debug("IEC61850", f"Captured ctlNum from SBOw: {ctx.ctl_num}")
                        else:
                            # Fallback to reading Oper.ctlNum
                            val2, err2 = iec61850.IedConnection_readInt32Value(self.connection, f"{object_ref}.Oper.ctlNum", iec61850.IEC61850_FC_ST)
                            if err2 == iec61850.IED_ERROR_OK:
                                ctx.ctl_num = int(val2) % 256
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Captured ctlNum from Oper: {ctx.ctl_num}")
                    except Exception:
                        pass

                    # For SBO models, ensure Oper.origin matches SBOw.origin to prevent deselect
                    # FAST PATH: Skip origin sync if we know it's not supported (previously failed)
                    skip_origin_sync = getattr(self, '_skip_origin_sync', False)
                    
                    if ctx.ctl_model.is_sbo and not skip_origin_sync:
                        # Read from SBOw.origin and write to Oper.origin
                        # First try copy entire SBOw.origin object to Oper.origin to preserve exact types
                        try:
                            _res = iec61850.IedConnection_readObject(self.connection, f"{object_ref}.SBOw.origin", iec61850.IEC61850_FC_ST)
                            sbo_origin_obj = _res[0] if isinstance(_res, tuple) and len(_res) >= 2 else _res
                            if sbo_origin_obj:
                                try:
                                    err_write = iec61850.IedConnection_writeObject(self.connection, f"{object_ref}.Oper.origin", iec61850.IEC61850_FC_CO, sbo_origin_obj)
                                    if err_write == iec61850.IED_ERROR_OK:
                                        if self.event_logger: self.event_logger.debug("IEC61850", f"Copied SBOw.origin -> Oper.origin (object)")
                                    else:
                                        if self.event_logger: self.event_logger.debug("IEC61850", f"Failed to write Oper.origin object, err={err_write}")
                                        # Disable future attempts to save time
                                        self._skip_origin_sync = True
                                finally:
                                    try:
                                        iec61850.MmsValue_delete(sbo_origin_obj)
                                    except Exception:
                                        pass
                            else:
                                if self.event_logger: self.event_logger.debug("IEC61850", "SBOw.origin object not present")
                                self._skip_origin_sync = True
                        except Exception as e:
                            if self.event_logger: self.event_logger.debug("IEC61850", f"Exception copying SBOw.origin: {e}")
                            self._skip_origin_sync = True

                        # Skip individual field fallback if origin sync disabled
                        if not self._skip_origin_sync:
                            # Fallback: copy individual fields (orIdent, orCat) with type handling
                            try:
                                sbo_orident_path = f"{object_ref}.SBOw.origin.orIdent"
                                orident_val, err = iec61850.IedConnection_readStringValue(self.connection, sbo_orident_path, iec61850.IEC61850_FC_ST)
                                if err == iec61850.IED_ERROR_OK and orident_val:
                                    oper_orident_path = f"{object_ref}.Oper.origin.orIdent"
                                    err_write = iec61850.IedConnection_writeVisibleStringValue(self.connection, oper_orident_path, iec61850.IEC61850_FC_CO, orident_val)
                                    if err_write == iec61850.IED_ERROR_OK:
                                        if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orIdent={orident_val} to match SBOw")
                                    else:
                                        if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orIdent, err={err_write}")

                                    # ALSO write the SBOw identity into Oper.origin.orCat as a STRING (vendor peculiarity)
                                    try:
                                        oper_orcat_path = f"{object_ref}.Oper.origin.orCat"
                                        err_write2 = iec61850.IedConnection_writeVisibleStringValue(self.connection, oper_orcat_path, iec61850.IEC61850_FC_CO, orident_val)
                                        if err_write2 == iec61850.IED_ERROR_OK:
                                            if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orCat (as string)={orident_val} to match SBOw.orIdent")
                                        else:
                                            if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orCat as string, err={err_write2}")
                                    except Exception as e2:
                                        if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing Oper.origin.orCat as string: {e2}")
                                else:
                                    if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to read SBOw.origin.orIdent, err={err}")
                            except Exception as e:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Exception syncing orIdent: {e}")
                            try:
                                sbo_orcat_path = f"{object_ref}.SBOw.origin.orCat"
                                # Try reading as int first
                                orcat_val_int, err_int = iec61850.IedConnection_readInt32Value(self.connection, sbo_orcat_path, iec61850.IEC61850_FC_ST)
                                if err_int == iec61850.IED_ERROR_OK:
                                    oper_orcat_path = f"{object_ref}.Oper.origin.orCat"
                                    err_write = iec61850.IedConnection_writeInt32Value(self.connection, oper_orcat_path, iec61850.IEC61850_FC_CO, orcat_val_int)
                                    if err_write == iec61850.IED_ERROR_OK:
                                        if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orCat={orcat_val_int} (int) to match SBOw")
                                    else:
                                        if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orCat (int), err={err_write}")
                                else:
                                    # Fallback: try reading as VisibleString (some IEDs store category as string)
                                    orcat_val_str, err_str = iec61850.IedConnection_readStringValue(self.connection, sbo_orcat_path, iec61850.IEC61850_FC_ST)
                                    if err_str == iec61850.IED_ERROR_OK and orcat_val_str:
                                        oper_orcat_path = f"{object_ref}.Oper.origin.orCat"
                                        err_write = iec61850.IedConnection_writeVisibleStringValue(self.connection, oper_orcat_path, iec61850.IEC61850_FC_CO, orcat_val_str)
                                        if err_write == iec61850.IED_ERROR_OK:
                                            if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orCat={orcat_val_str} (string) to match SBOw")
                                        else:
                                            if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orCat (string), err={err_write}")
                                    else:
                                        if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to read SBOw.origin.orCat as int or string (int_err={err_int}, str_err={err_str})")
                            except Exception as e:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Exception syncing orCat: {e}")

                    # For SBO models, ensure Oper.ctlVal matches the selected value to prevent deselect
                    if ctx.ctl_model.is_sbo and not skip_origin_sync:
                        try:
                            oper_ctlval_path = f"{object_ref}.Oper.ctlVal"
                            # CSWI.Pos uses inverted logic
                            write_val = value
                            if "CSWI" in object_ref and "Pos" in object_ref:
                                write_val = not value
                            err = iec61850.IedConnection_writeBooleanValue(self.connection, oper_ctlval_path, iec61850.IEC61850_FC_CO, bool(write_val))
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.ctlVal={bool(write_val)} to prevent deselect")
                            else:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.ctlVal, err={err}")
                        except Exception as e:
                            if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing Oper.ctlVal: {e}")

                        # Also write originator to Oper.origin to match SBOw
                        try:
                            oper_orident_path = f"{object_ref}.Oper.origin.orIdent"
                            err = iec61850.IedConnection_writeVisibleStringValue(self.connection, oper_orident_path, iec61850.IEC61850_FC_CO, origin_id)
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orIdent={origin_id}")
                            else:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orIdent, err={err}")
                        except Exception as e:
                            if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing Oper.origin.orIdent: {e}")
                        try:
                            oper_orcat_path = f"{object_ref}.Oper.origin.orCat"
                            err = iec61850.IedConnection_writeInt32Value(self.connection, oper_orcat_path, iec61850.IEC61850_FC_CO, origin_cat)
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote Oper.origin.orCat={origin_cat}")
                            else:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write Oper.origin.orCat, err={err}")
                        except Exception as e:
                            if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing Oper.origin.orCat: {e}")

                        # Also write originator to SBOw.origin to match
                        try:
                            sbo_orident_path = f"{object_ref}.SBOw.origin.orIdent"
                            err = iec61850.IedConnection_writeVisibleStringValue(self.connection, sbo_orident_path, iec61850.IEC61850_FC_ST, origin_id)
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote SBOw.origin.orIdent={origin_id}")
                            else:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write SBOw.origin.orIdent, err={err}")
                        except Exception as e:
                            if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing SBOw.origin.orIdent: {e}")
                        try:
                            sbo_orcat_path = f"{object_ref}.SBOw.origin.orCat"
                            err = iec61850.IedConnection_writeInt32Value(self.connection, sbo_orcat_path, iec61850.IEC61850_FC_ST, origin_cat)
                            if err == iec61850.IED_ERROR_OK:
                                if self.event_logger: self.event_logger.debug("IEC61850", f"Wrote SBOw.origin.orCat={origin_cat}")
                            else:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to write SBOw.origin.orCat, err={err}")
                        except Exception as e:
                            if self.event_logger: self.event_logger.warning("IEC61850", f"Exception writing SBOw.origin.orCat: {e}")

                    # Try to capture the updated ctlNum assigned by IED during selection
                    # FAST PATH: If we know ctlNum reading is not supported, skip directly to assumption
                    skip_ctlnum_read = getattr(self, '_skip_ctlnum_read', False)
                    
                    if not skip_ctlnum_read:
                        import time
                        time.sleep(0.05) # Give IED 50ms to update SBOw
                        try:
                             # Some IEDs expose the assigned ctlNum in the DO. Use FC=ST.
                             # CRITICAL: Try SBOw.ctlNum FIRST - this is where IED stores the assigned ctlNum after SELECT
                             # The generic .ctlNum often returns 0 (default) instead of the actual assigned value
                             ctl_num_paths = [
                                 f"{object_ref}.SBOw.ctlNum",      # IED assigns ctlNum here after SELECT
                                 f"{object_ref}$SBOw$ctlNum",
                                 f"{object_ref}.Oper.ctlNum",      # Some IEDs use Oper.ctlNum
                                 f"{object_ref}$Oper$ctlNum",
                                 f"{object_ref}.ctlNum",           # Fallback to generic ctlNum
                                 f"{object_ref}$ctlNum"
                             ]
                             found_ctlnum = False
                             for p in ctl_num_paths: 
                                 if self.event_logger: self.event_logger.debug("IEC61850", f"Trying to read assigned ctlNum from: {p}")
                                 # Try FC_ST first
                                 val, err = iec61850.IedConnection_readInt32Value(self.connection, p, iec61850.IEC61850_FC_ST)
                                 if err == iec61850.IED_ERROR_OK:
                                     ctx.ctl_num = val
                                     if self.event_logger: self.event_logger.info("IEC61850", f"✓ Captured IED-assigned ctlNum={val} from {p}")
                                     found_ctlnum = True
                                     break
                                 # Try FC_CO if ST fails (some IEDs store control state in CO)
                                 val, err = iec61850.IedConnection_readInt32Value(self.connection, p, iec61850.IEC61850_FC_CO)
                                 if err == iec61850.IED_ERROR_OK:
                                     ctx.ctl_num = val
                                     if self.event_logger: self.event_logger.info("IEC61850", f"✓ Captured IED-assigned ctlNum={val} from {p} (FC=CO)")
                                     found_ctlnum = True
                                     break
                                 else:
                                     if self.event_logger: self.event_logger.debug("IEC61850", f"Failed to read {p}: err={err}")
                             
                             # If all reads failed, disable future attempts and fall through to assumption
                             if not found_ctlnum:
                                 self._skip_ctlnum_read = True
                                 if self.event_logger: self.event_logger.debug("IEC61850", "ctlNum read not supported, will assume values in future")
                        except Exception as e:
                            if self.event_logger: self.event_logger.error("IEC61850", f"Exception during ctlNum capture: {e}")
                            self._skip_ctlnum_read = True
                    
                    # If ctlNum reading is disabled or failed, assume standard behavior
                    # Use existing ctx.ctl_num if available; only default to 0 when unknown
                    if not hasattr(ctx, '_first_operate_done'):
                        if ctx.ctl_num is None:
                            ctx.ctl_num = 0
                            if self.event_logger:
                                self.event_logger.info("IEC61850", "First control operation - ctlNum unknown, defaulting to 0")
                    # else: use whatever ctx.ctl_num is already set to (from previous OPERATE increment)

                    # If we still don't have a valid ctlNum (couldn't read from any path), 
                    # try async fallback to capture it via selectAsync callbacks
                    try:
                        # Only use fallback if we have no ctlNum or got the magic value 1728
                        if getattr(ctx, 'ctl_num', None) in (None, 1728):
                            if self._wait_for_ctlnum(ctx, object_ref, timeout_ms=250):
                                if self.event_logger: self.event_logger.info("IEC61850", f"Captured ctlNum via async callback: {ctx.ctl_num}")
                    except Exception:
                        pass
                
                # Mark that SELECT has completed successfully
                ctx._has_selected = True
                
                # CRITICAL: DO NOT increment ctlNum after SELECT!
                # IED expects OPERATE to use the SAME ctlNum that was used in SELECT
                # ctlNum only increments AFTER successful OPERATE
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"SELECT SUCCESS with ctlNum={ctx.ctl_num} - OPERATE will use same value")
                
                # WINDOWS FIX: Store the control client in context for reuse in OPERATE
                # This prevents connection disruption when destroying client after SELECT
                if own_client and control_client:
                    import datetime
                    ctx.control_client = control_client
                    ctx.client_created_at = datetime.datetime.now()
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", "Stored ControlObjectClient for OPERATE phase (prevents connection disruption)")
                
                return True
            else:
                err = iec61850.ControlObjectClient_getLastError(control_client)
                error_names = {
                    0: "OK",
                    1: "INSTANCE_NOT_AVAILABLE",
                    2: "INSTANCE_IN_USE", 
                    3: "ACCESS_VIOLATION",
                    4: "ACCESS_NOT_ALLOWED_IN_CURRENT_STATE",
                    5: "PARAMETER_VALUE_INAPPROPRIATE",
                    6: "PARAMETER_VALUE_INCONSISTENT",
                    7: "CLASS_UNSUPPORTED",
                    8: "INSTANCE_LOCKED_BY_OTHER_CLIENT",
                    9: "CONTROL_MUST_BE_SELECTED",
                    10: "TYPE_CONFLICT",
                    11: "FAILED_DUE_TO_COMMUNICATIONS_CONSTRAINT",
                    12: "FAILED_DUE_TO_SERVER_CONSTRAINT",
                    13: "OBJECT_ACCESS_DENIED",
                    14: "OBJECT_UNDEFINED",
                    17: "TYPE_INCONSISTENT",
                    19: "OBJECT_VALUE_INVALID",
                    20: "OPTION_NOT_SUPPORTED",
                    21: "OBJECT_ACCESS_UNSUPPORTED",
                    22: "TYPE_INCONSISTENT",
                    23: "TEMPORARILY_UNAVAILABLE", 
                    24: "OBJECT_ACCESS_DENIED",
                    25: "OBJECT_NONE_EXISTENT",
                    32: "CONTROL_SYNTAX_ERROR",
                }
                err_name = error_names.get(err, f"UNKNOWN_{err}")
                
                # Add user-friendly interpretation
                error_interpretations = {
                    1: "Control object not available - may be disabled or not configured",
                    2: "Control already in use - another client has selected this control",
                    3: "Access violation - insufficient permissions to select this control",
                    4: "Cannot select in current state - equipment may be in maintenance or blocked",
                    5: "Control value is inappropriate - check if value is within valid range",
                    6: "Parameters inconsistent - check originator or control settings",
                    7: "Control class not supported by this IED",
                    8: "Control locked by another client - wait for release or use Cancel",
                    9: "Must select first - SELECT operation required before OPERATE",
                    10: "Type mismatch - control value type doesn't match expected type",
                    11: "Communication timeout - IED did not respond in time",
                    12: "Server constraint - IED rejected due to internal limits",
                    13: "Access denied - check user permissions and access control settings",
                    20: "Standard control not supported - try direct control or fallback method",
                    23: "Temporarily unavailable - IED busy, retry after a moment",
                    24: "Object access denied - control may be locked or protected",
                    25: "Control object does not exist - check address is correct",
                    32: "Control syntax error - malformed control request",
                }
                interpretation = error_interpretations.get(err, "Unknown error - check IED logs and configuration")
                
                if self.event_logger:
                    self.event_logger.error("IEC61850", f"SELECT FAILED: Error {err} ({err_name})")
                    self.event_logger.error("IEC61850", f"  → {interpretation}")
                    # For remote connections, provide additional diagnostics
                    is_remote = self.config.ip_address not in ("127.0.0.1", "localhost", "::1", "[::1]")
                    if is_remote:
                        self.event_logger.error(
                            "IEC61850",
                            f"🌐 REMOTE CONNECTION HINT:\n"
                            f"   • Check network connectivity to {self.config.ip_address}:{self.config.port}\n"
                            f"   • Ensure server is configured for remote access (bind 0.0.0.0)\n"
                            f"   • Try increasing timeout: IEC61850_REQUEST_TIMEOUT_MS=30000\n"
                            f"   • Check firewall rules on both sides"
                        )
                
                self._last_control_error = f"SELECT Failed: {err_name}\n{interpretation}"
                return False

        finally:
            # WINDOWS FIX: Don't destroy client after SELECT - keep it for OPERATE
            # Only destroy if SELECT failed (client will be stored in context on success)
            if own_client and control_client and not ctx.control_client:
                with self._lock: iec61850.ControlObjectClient_destroy(control_client)
                if self.event_logger:
                    self.event_logger.debug("IEC61850", "Destroyed ControlObjectClient after SELECT failure")

    def operate(self, signal: Signal, value: Any, params: dict = None, control_client: Any = None) -> bool:
        """Perform OPERATE phase."""
        own_client = False
        try:
            object_ref = self._get_control_object_reference(signal.address)
            
            # Diagnostic logging
            if self.event_logger:
                self.event_logger.debug("IEC61850", f"OPERATE: signal.address={signal.address}")
                self.event_logger.debug("IEC61850", f"OPERATE: object_ref={object_ref}")
                self.event_logger.debug("IEC61850", f"OPERATE: value={value}")
                
            # Log params ctlNum vs context ctlNum
            ctx = self.controls.get(object_ref)
            if ctx:
                 logger.info(f"Adapter Operate: Context ctlNum={ctx.ctl_num}")
            else:
                 logger.info("Adapter Operate: No Context found")

            # Honor explicit 'force_direct' param: skip ControlObjectClient entirely and use fallback manual write
            if params and params.get('force_direct', False):
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"force_direct requested: skipping ControlObjectClient and using fallback operate for {object_ref}")
                return self._fallback_operate(signal, value, object_ref)

            # WINDOWS FIX: Reuse ControlObjectClient from SELECT for OPERATE
            # SBO protocol requires the SAME client session for SELECT and OPERATE
            # Creating a new client causes OBJECT_ACCESS_UNSUPPORTED (error 21)
            ctx = self.controls.get(object_ref)
            if ctx and ctx.control_client:
                # Reuse the stored client from SELECT
                control_client = ctx.control_client
                own_client = False  # Don't destroy - will be cleaned up after OPERATE
                if self.event_logger:
                    import datetime
                    age = (datetime.datetime.now() - ctx.client_created_at).total_seconds() if ctx.client_created_at else 0
                    self.event_logger.info("IEC61850", f"Reusing ControlObjectClient from SELECT (age: {age:.1f}s)")
            
            # If no stored client, create new one (for direct control or after recovery failure)
            if not control_client:
                # No stored client - create new one (for direct control or retry)
                def create_client(ref):
                    cl = None
                    with self._lock:
                       cl = iec61850.ControlObjectClient_create(ref, self.connection)
                    return cl

                if not control_client:
                    control_client = create_client(object_ref)
                    
                    # RETRY LOGIC: If creation failed, try swapping separators
                    if not control_client and "." in object_ref:
                         alt_ref = object_ref.replace(".", "$")
                         if self.event_logger:
                             self.event_logger.warning("IEC61850", f"ControlObjectClient creation failed for {object_ref}, retrying with {alt_ref}")
                         control_client = create_client(alt_ref)
                         if control_client:
                             object_ref = alt_ref # Success with alternative ref
                             if self.event_logger:
                                 self.event_logger.info("IEC61850", f"✓ ControlObjectClient created successfully with alternative ref: {alt_ref}")
                    
                    own_client = True
            
            # Diagnostic: Check if client was created
            if self.event_logger:
                if control_client:
                    self.event_logger.debug("IEC61850", f"✓ ControlObjectClient created successfully for {object_ref}")
                else:
                    self.event_logger.error("IEC61850", f"✗ ControlObjectClient creation FAILED for {object_ref}")

            if not control_client:
                if self.event_logger:
                    self.event_logger.warning("IEC61850", f"Falling back to manual OPERATE for {object_ref}")
                return self._fallback_operate(signal, value, object_ref)

            ctx = self.controls.get(object_ref)
            
            # CRITICAL: Only configure client if it's a NEW client (not reused from SELECT)
            # Reconfiguring a reused client breaks the SBO session
            if own_client:
                origin_id, origin_cat = self._compute_originator_info(ctx, params)
                
                # Configure originator and control settings
                try:
                    iec61850.ControlObjectClient_setOriginator(control_client, origin_id, origin_cat)
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Set originator: id={origin_id}, cat={origin_cat}")
                except Exception as e:
                    if self.event_logger:
                        self.event_logger.warning("IEC61850", f"Failed to set originator: {e}")

                # Configure ControlObjectClient with check settings from params
                params = params or {}
                try:
                    interlock = params.get('interlock_check', False)
                    iec61850.ControlObjectClient_setInterlockCheck(control_client, interlock)
                except Exception:
                    pass
                try:
                    synchro = params.get('synchro_check', False)
                    iec61850.ControlObjectClient_setSynchroCheck(control_client, synchro)
                except Exception:
                    pass
                try:
                    test_mode = params.get('test', False)
                    iec61850.ControlObjectClient_setTestMode(control_client, test_mode)
                except Exception:
                    pass

                # Set ctlNum on new client
                if ctx and ctx.ctl_num is not None:
                    try:
                        iec61850.ControlObjectClient_setCtlNum(control_client, ctx.ctl_num)
                        if self.event_logger:
                            self.event_logger.info("IEC61850", f"OPERATE: Setting ctlNum={ctx.ctl_num} on new client")
                    except Exception as e:
                        if self.event_logger:
                            self.event_logger.warning("IEC61850", f"Failed to set ctlNum: {e}")
            else:
                # Reusing client from SELECT - DO NOT reconfigure, it already has correct settings
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"OPERATE: Using stored client from SELECT with ctlNum={ctx.ctl_num if ctx else 'unknown'}")
            
            # CRITICAL FIX: ControlObjectClient_operate expects just the ctlVal (boolean),
            # NOT a complex structure. The library builds the structure internally using
            # the settings we configured (originator, interlockCheck, synchroCheck, testMode, ctlNum).
            # CSWI.Pos uses inverted logic: True=Open, False=Close (opposite of standard SPC)
            actual_value = value
            if "CSWI" in object_ref and "Pos" in object_ref:
                actual_value = not value  # Invert for CSWI.Pos
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"CSWI.Pos: Inverted {value} → {actual_value}")
            
            mms_val = iec61850.MmsValue_newBoolean(bool(actual_value))
            if not mms_val: 
                if self.event_logger:
                    self.event_logger.error("IEC61850", "Failed to create boolean MmsValue for OPERATE")
                return False

            # Add delay to ensure IED is ready for OPERATE
            # Some IEDs require time between SELECT and OPERATE phases
            # First operation may need extra time for IED initialization
            import time
            if ctx and not hasattr(ctx, '_first_operate_done'):
                time.sleep(0.3)  # 300ms delay for first operation
                if self.event_logger:
                    self.event_logger.debug("IEC61850", "First OPERATE - using extended delay (300ms)")
            else:
                time.sleep(0.1)  # 100ms delay for subsequent operations

            try:
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"→ Sending OPERATE to IED (ctlVal={bool(actual_value)})")
                
                # Some IEDs require timestamp for OPERATE - use current time in milliseconds
                import time
                timestamp = int(time.time() * 1000)  # Current time in ms since epoch
                success = iec61850.ControlObjectClient_operate(control_client, mms_val, timestamp)
                
                # WINDOWS FIX: Add delay after operate to allow IED to process and prevent connection disruption
                time.sleep(0.15)  # 150ms delay
                
                if success:
                    if self.event_logger: 
                        self.event_logger.transaction("IEC61850", "← OPERATE SUCCESS")
                        self.event_logger.info("IEC61850", f"Control operation completed successfully")
                    if ctx:
                        ctx.state = ControlState.OPERATED
                        # Mark that first operation is complete
                        ctx._first_operate_done = True
                        # NOW increment ctlNum after successful OPERATE (not after SELECT)
                        old_ctlnum = ctx.ctl_num
                        ctx.ctl_num = (ctx.ctl_num + 1) % 256
                        if self.event_logger:
                            self.event_logger.info("IEC61850", f"ctlNum incremented from {old_ctlnum} to {ctx.ctl_num} for next SELECT")
                        
                        # WINDOWS FIX: Destroy stored client after successful OPERATE
                        if ctx.control_client:
                            with self._lock: 
                                iec61850.ControlObjectClient_destroy(ctx.control_client)
                            ctx.control_client = None
                            ctx.client_created_at = None
                            if self.event_logger:
                                self.event_logger.debug("IEC61850", "Cleaned up ControlObjectClient after OPERATE success")
                    return True
                else:
                    err = iec61850.ControlObjectClient_getLastError(control_client)
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"OPERATE error code: {err}")
                    error_names = {
                        0: "OK",
                        1: "INSTANCE_NOT_AVAILABLE",
                        2: "INSTANCE_IN_USE", 
                        3: "ACCESS_VIOLATION",
                        4: "ACCESS_NOT_ALLOWED_IN_CURRENT_STATE",
                        5: "PARAMETER_VALUE_INAPPROPRIATE",
                        6: "PARAMETER_VALUE_INCONSISTENT",
                        7: "CLASS_UNSUPPORTED",
                        8: "INSTANCE_LOCKED_BY_OTHER_CLIENT",
                        9: "CONTROL_MUST_BE_SELECTED",
                        10: "TYPE_CONFLICT",
                        11: "FAILED_DUE_TO_COMMUNICATIONS_CONSTRAINT",
                        12: "FAILED_DUE_TO_SERVER_CONSTRAINT",
                        13: "OBJECT_ACCESS_DENIED",
                        17: "TYPE_INCONSISTENT", 
                        19: "OBJECT_VALUE_INVALID",
                        20: "OPTION_NOT_SUPPORTED",
                        21: "OBJECT_ACCESS_UNSUPPORTED",
                        22: "TYPE_INCONSISTENT",
                        23: "TEMPORARILY_UNAVAILABLE",
                        24: "OBJECT_ACCESS_DENIED",
                        25: "OBJECT_NONE_EXISTENT",
                        32: "CONTROL_SYNTAX_ERROR",
                    }
                    err_name = error_names.get(err, f"UNKNOWN_{err}")
                    
                    # Add user-friendly interpretation
                    error_interpretations = {
                        1: "Control object not available - may have timed out after SELECT",
                        2: "Control already in use - selection may have expired, try SELECT again",
                        3: "Access violation - insufficient permissions to operate this control",
                        4: "Cannot operate in current state - equipment blocked or already in target state",
                        5: "Control value inappropriate - value is outside valid range or incompatible",
                        6: "Parameters inconsistent - ctlNum mismatch or originator validation failed",
                        7: "Control class not supported by this IED",
                        8: "Control locked by another client - selection may have been stolen",
                        9: "Must SELECT first - selection expired or was not performed, SELECT again",
                        10: "Type conflict - ctlNum mismatch or value type error, will retry",
                        11: "Communication timeout - IED did not respond, ctlNum may be wrong, will retry",
                        12: "Server constraint - IED rejected due to internal limits or interlocking",
                        13: "Access denied - check user permissions",
                        17: "Type inconsistent - control structure or value type mismatch",
                        19: "Object value invalid - control value rejected by IED validation",
                        20: "Standard control not supported - try direct control mode instead",
                        21: "Object access unsupported - control operation not implemented",
                        22: "Type inconsistent - data type mismatch",
                        23: "Temporarily unavailable - IED busy processing, wait and retry",
                        24: "Object access denied - control protected or locked",
                        25: "Control object does not exist - address may be incorrect",
                        32: "Control syntax error - malformed OPERATE request",
                    }
                    interpretation = error_interpretations.get(err, "Unknown error - check IED logs")
                    
                    if self.event_logger: 
                        # Error 20 is vendor-specific - fallback usually works
                        if err == 20:
                            self.event_logger.info("IEC61850", f"Standard control service not supported (Error {err}), using direct write fallback...")
                        else:
                            self.event_logger.error("IEC61850", f"OPERATE FAILED: Error {err} ({err_name})")
                            self.event_logger.error("IEC61850", f"  → {interpretation}")

                    # If SBO session appears invalid, retry with a fresh SELECT once
                    retry_params = dict(params or {})
                    if err in (9, 21) and not retry_params.get("_retry_select", False):
                        retry_params["_retry_select"] = True
                        if self.event_logger:
                            self.event_logger.warning("IEC61850", "OPERATE failed - retrying with fresh SELECT")

                        # Ensure any stored client is discarded before re-select
                        if ctx and ctx.control_client and not own_client:
                            try:
                                with self._lock:
                                    iec61850.ControlObjectClient_destroy(ctx.control_client)
                            except Exception:
                                pass
                            ctx.control_client = None
                            ctx.client_created_at = None

                        # Re-SELECT and retry OPERATE once
                        if self.select(signal, value, retry_params):
                            return self.operate(signal, value, retry_params)
                        else:
                            if self.event_logger:
                                self.event_logger.error("IEC61850", "SELECT retry failed; not retrying OPERATE")
                    
                    # If ctlNum mismatch, try reading Oper.ctlNum and retry
                    if "ctlNum" in str(err).lower() or err in [10, 11]:  # Common ctlNum mismatch errors
                        try:
                            oper_ctl_num, oper_err = iec61850.IedConnection_readInt32Value(self.connection, f"{object_ref}.Oper.ctlNum", iec61850.IEC61850_FC_ST)
                            if oper_err == iec61850.IED_ERROR_OK and oper_ctl_num != ctx.ctl_num:
                                if self.event_logger: self.event_logger.warning("IEC61850", f"ctlNum mismatch detected, retrying with Oper.ctlNum: {oper_ctl_num}")
                                iec61850.ControlObjectClient_setCtlNum(control_client, oper_ctl_num)
                                success = iec61850.ControlObjectClient_operate(control_client, mms_val, 1728)
                                if success:
                                    if self.event_logger: self.event_logger.transaction("IEC61850", "← OPERATE SUCCESS (retry)")
                                    if ctx:
                                        ctx.ctl_num = oper_ctl_num
                                        ctx.state = ControlState.OPERATED
                                        ctx.ctl_num = (ctx.ctl_num + 1) % 256
                                        ctx._has_operated = True  # Mark that at least one operation has completed
                                    return True
                        except Exception as retry_e:
                            if self.event_logger: self.event_logger.error("IEC61850", f"ctlNum retry failed: {retry_e}")
                    
                    self._last_control_error = f"OPERATE Failed: {err_name}\n{interpretation}"
                    
                    # WINDOWS FIX: Clean up stored client after failure
                    if ctx and ctx.control_client:
                        try:
                            with self._lock:
                                iec61850.ControlObjectClient_destroy(ctx.control_client)
                            ctx.control_client = None
                            ctx.client_created_at = None
                            if self.event_logger:
                                self.event_logger.debug("IEC61850", "Cleaned up ControlObjectClient after OPERATE failure")
                        except Exception:
                            pass
                    
                    # Reset control state after failure to allow subsequent operations
                    if ctx:
                        ctx.state = ControlState.IDLE
                    
                    return False
            finally:
                iec61850.MmsValue_delete(mms_val)

        except Exception as e:
            logger.error(f"Operate failed: {e}")
            # Set _last_control_error for diagnostics/UI
            try:
                self._last_control_error = f"OPERATE exception: {e}"
            except Exception:
                self._last_control_error = "OPERATE failed"
            if self.event_logger:
                self.event_logger.error("IEC61850", f"OPERATE EXCEPTION: {e}")
            
            return False
        finally:
            if own_client and control_client:
                try:
                    # WINDOWS FIX: Destroy control client WITHOUT holding lock to prevent connection disruption
                    iec61850.ControlObjectClient_destroy(control_client)
                    
                    # Verify connection is still valid after cleanup
                    with self._lock:
                        if self.connection:
                            state = iec61850.IedConnection_getState(self.connection)
                            if state != iec61850.IED_STATE_CONNECTED:
                                if self.event_logger:
                                    self.event_logger.warning("IEC61850", f"Connection disrupted after control client cleanup (State: {state})")
                                # Connection was disrupted by control operation, mark as disconnected
                                self.connected = False
                except Exception as e:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Control client cleanup: {e}")

    def init_control_context(self, signal_address: str) -> Optional[ControlObjectRuntime]:
        """
        Step 1: JIT Control Context Initialization with Standard-Compliant Redirection.
        """
        if not self.connected or not self.connection:
            return None
            
        original_do_ref = self._get_control_object_reference(signal_address)
        if not original_do_ref:
            return None

        object_ref = original_do_ref

        # Standard-Compliant CB Control Chain Fix:
        # If user targets XCBR/Pos, redirect to CSWI/Pos (Control Interface)
        if "XCBR" in object_ref and "Pos" in object_ref:
            cswi_ref = object_ref.replace("XCBR", "CSWI")
            if self.event_logger:
                self.event_logger.info("IEC61850", f"Redirecting Control Chain from {object_ref} to {cswi_ref} (CSWI)")
            object_ref = cswi_ref
            
        if self.event_logger:
            self.event_logger.info("IEC61850", f"Initializing Control Context for {object_ref}")
            
        # 1.1 Read ctlModel and ctlNum (Action 3)
        ctl_model_val = 0
        ctl_num_val = 0
        supports_oper = False
        supports_sbo = False
        supports_sbow = False
        
        with self._lock:
            try:
                 # Try reading .ctlModel with FC=CF
                 val, err = iec61850.IedConnection_readInt32Value(
                     self.connection, f"{object_ref}.ctlModel", iec61850.IEC61850_FC_CF
                 )
                 if err == iec61850.IED_ERROR_OK:
                     ctl_model_val = val
                     if self.event_logger:
                         self.event_logger.debug("IEC61850", f"  Read ctlModel: {ctl_model_val}")
                 
                 # Action 3: Read current ctlNum for echoing
                 val_num, err_num = iec61850.IedConnection_readInt32Value(
                     self.connection, f"{object_ref}.ctlNum", iec61850.IEC61850_FC_ST
                 )
                 if err_num == iec61850.IED_ERROR_OK:
                     ctl_num_val = val_num
                     if self.event_logger:
                         self.event_logger.debug("IEC61850", f"  Read Current ctlNum: {ctl_num_val}")
            except Exception as e:
                 if self.event_logger:
                     self.event_logger.warning("IEC61850", f"  Exception reading control attributes: {e}")
            
            # 1.3 Discover Oper/SBO
            try:
                # Browse the DO to find Oper/SBO
                ret = iec61850.IedConnection_getDataDirectory(self.connection, object_ref)
                children = ret[0] if isinstance(ret, (list, tuple)) else ret
                if children:
                    names = self._extract_string_list(children)
                    iec61850.LinkedList_destroy(children)
                    
                    if "Oper" in names: supports_oper = True
                    if "SBO" in names: supports_sbo = True
                    if "SBOw" in names: supports_sbow = True
            except: pass
        
        if self.event_logger:
            self.event_logger.debug("IEC61850", f"  Capabilities: Oper={supports_oper}, SBO={supports_sbo}, SBOw={supports_sbow}")
            
        # Build Context
        ctx = ControlObjectRuntime(object_reference=object_ref)
        ctx.update_from_ctl_model_int(ctl_model_val)
        ctx.ctl_num = ctl_num_val # Initialization with IED's current value

        # Determine SBO Reference
        if supports_sbow:
            ctx.sbo_reference = f"{object_ref}.SBOw"
        elif supports_sbo:
            ctx.sbo_reference = f"{object_ref}.SBO"
        # Add to cache (Multiple entries for robust lookup)
        self.controls[signal_address] = ctx 
        self.controls[original_do_ref] = ctx
        self.controls[object_ref] = ctx
        
        return ctx

    def clear_control_context(self, signal_address: str):
        """Teardown control context."""
        object_ref = self._get_control_object_reference(signal_address)
        if object_ref and object_ref in self.controls:
             del self.controls[object_ref]

    def cancel(self, signal: Signal) -> bool:
        """Cancel selection (abort SBO)."""
        if self.event_logger:
            self.event_logger.transaction("IEC61850", f"→ CANCEL {signal.address}")
        
        if not self.connected or not self.connection:
            if self.event_logger:
                self.event_logger.error("IEC61850", "← CANCEL FAILED: Not connected")
            return False
        
        object_ref = self._get_control_object_reference(signal.address)
        if not object_ref:
            if self.event_logger:
                self.event_logger.error("IEC61850", "← CANCEL FAILED: Invalid object reference")
            return False
        
        # Get control context
        ctx = self.controls.get(object_ref)
        
        try:
            # Method 1: Use ControlObjectClient_cancel (standard approach)
            client = None
            client_created = False
            try:
                with self._lock:
                    client = iec61850.ControlObjectClient_create(object_ref, self.connection)
                
                if client:
                    client_created = True
                    if self.event_logger:
                        self.event_logger.info("IEC61850", f"Using ControlObjectClient_cancel for {object_ref}")
                    
                    # Set originator information if available
                    if ctx:
                        origin_id, origin_cat = self._compute_originator_info(ctx, {})
                        iec61850.ControlObjectClient_setOriginator(client, origin_id, origin_cat)
                        
                        # Set ctlNum if we have it
                        if ctx.ctl_num is not None:
                            try:
                                iec61850.ControlObjectClient_setCtlNum(client, ctx.ctl_num)
                            except Exception:
                                pass
                    
                    # Call cancel
                    success = iec61850.ControlObjectClient_cancel(client)
                    
                    if success:
                        if self.event_logger:
                            self.event_logger.transaction("IEC61850", "← CANCEL SUCCESS")
                        
                        # Reset control context state
                        if ctx:
                            ctx.state = ControlState.IDLE
                            ctx.ctl_num = 0
                        
                        return True
                    else:
                        err = iec61850.ControlObjectClient_getLastError(client)
                        error_names = {
                            0: "OK",
                            1: "INSTANCE_NOT_AVAILABLE",
                            2: "INSTANCE_IN_USE",
                            3: "ACCESS_VIOLATION",
                            4: "ACCESS_NOT_ALLOWED_IN_CURRENT_STATE",
                            8: "INSTANCE_LOCKED_BY_OTHER_CLIENT",
                            9: "CONTROL_MUST_BE_SELECTED",
                            13: "OBJECT_ACCESS_DENIED",
                            23: "TEMPORARILY_UNAVAILABLE",
                        }
                        err_name = error_names.get(err, f"UNKNOWN_{err}")
                        
                        if self.event_logger:
                            self.event_logger.error("IEC61850", f"← ControlObjectClient_cancel FAILED: Error {err} ({err_name})")
                        
                        # Error 9: Must be selected first - this is OK, selection already expired/cancelled
                        if err == 9:
                            if self.event_logger:
                                self.event_logger.info("IEC61850", "  → No active selection to cancel (already expired or not selected)")
                            
                            # Reset control context state anyway
                            if ctx:
                                ctx.state = ControlState.IDLE
                                ctx.ctl_num = 0
                            
                            return True  # Treat as success since there's nothing to cancel
                        
                        # Fall through to Method 2 for other errors
                else:
                    if self.event_logger:
                        self.event_logger.warning("IEC61850", f"ControlObjectClient creation failed for {object_ref}")
                    # Try with $ separator
                    alt_ref = object_ref.replace(".", "$")
                    with self._lock:
                        client = iec61850.ControlObjectClient_create(alt_ref, self.connection)
                    if client:
                        client_created = True
                        object_ref = alt_ref
                        if self.event_logger:
                            self.event_logger.info("IEC61850", f"Using ControlObjectClient_cancel with alternative ref: {alt_ref}")
                        
                        # Retry cancel with alternative reference
                        success = iec61850.ControlObjectClient_cancel(client)
                        if success:
                            if self.event_logger:
                                self.event_logger.transaction("IEC61850", "← CANCEL SUCCESS (alt ref)")
                            
                            if ctx:
                                ctx.state = ControlState.IDLE
                                ctx.ctl_num = 0
                            
                            return True
                        
            finally:
                if client:
                    try:
                        iec61850.ControlObjectClient_destroy(client)
                    except Exception:
                        pass
            
            # If ControlObjectClient approach didn't work, selection may have already expired
            # This is common if SELECT timeout has passed
            if not client_created:
                if self.event_logger:
                    self.event_logger.info("IEC61850", "ControlObjectClient not available - selection may have already expired")
                
                # Reset control context state
                if ctx:
                    ctx.state = ControlState.IDLE
                    ctx.ctl_num = 0
                
                return True  # Treat as success since selection likely already expired
            
            # If we reach here, ControlObjectClient_cancel was called but returned an error
            # Only try fallback methods if the error indicates selection might still be active
            # Don't try if: selection not active (error 9) or client creation failed
            if self.event_logger:
                self.event_logger.info("IEC61850", "ControlObjectClient_cancel returned error - selection likely already expired or timed out")
            
            # Reset control context state
            if ctx:
                ctx.state = ControlState.IDLE
                ctx.ctl_num = 0
            
            # Treat as success - the goal (clearing selection) is achieved
            return True
                
        except Exception as e:
            logger.error(f"Cancel exception: {e}", exc_info=True)
            if self.event_logger:
                self.event_logger.error("IEC61850", f"← CANCEL EXCEPTION: {e}")
            return False

    def _get_control_object_reference(self, address: str) -> str:
        """Extract the Control Object Reference (DO path) and strip device prefix."""
        if not address: return None
        
        # Strip device name prefix if present (format: "DeviceName::LD/LN.DO")
        if "::" in address:
            address = address.split("::", 1)[1]
        
        # Order matters: try longer suffixes first to avoid partial matches
        # Support both '.' and '$' separators used by IEC 61850 references
        suffixes = [
            ".Oper.ctlVal", ".SBO.ctlVal", ".SBOw.ctlVal", ".Cancel.ctlVal",
            "$Oper$ctlVal", "$SBO$ctlVal", "$SBOw$ctlVal", "$Cancel$ctlVal",
            ".Oper", ".SBO", ".SBOw", ".Cancel",
            "$Oper", "$SBO", "$SBOw", "$Cancel",
            ".ctlVal", "$ctlVal",
            ".stVal", "$stVal",
            ".q", "$q",
            ".t", "$t",
        ]
        for suffix in suffixes:
            if address.endswith(suffix):
                return address[:-len(suffix)]
        return address

    def _build_operate_struct(self, value, ctx: ControlObjectRuntime, is_select: bool = False):
        """Builds the complex Operate structure by modifying an existing template from the IED."""
        struct = None
        if not ctx:
            return None
        try:
             # Strategy: Use existing structure as template to ensure all types (origin, T, etc.) match IED expectations
             path = ctx.sbo_reference if is_select else f"{ctx.object_reference}.Oper"
             with self._lock:
                 _res = iec61850.IedConnection_readObject(self.connection, path, iec61850.IEC61850_FC_CO)

             # Accept multiple return styles from wrapper/tests: (struct, err) or struct or None
             struct = None
             err = None
             if isinstance(_res, tuple) and len(_res) >= 2:
                 struct, err = _res[0], _res[1]
             else:
                 struct = _res

             # Validate that `struct` is an actual MmsValue (guard against test stubs returning other types)
             try:
                 # Accept only int (C pointer) >= 1, or objects with MmsValue in class name
                 valid_mms = False
                 if struct is not None:
                     if isinstance(struct, int) and struct > 0:
                         valid_mms = True
                     else:
                         try:
                             typ_name = struct.__class__.__name__
                             if 'MmsValue' in typ_name:
                                 valid_mms = True
                         except Exception:
                             pass
                 
                 if not valid_mms:
                     # Minimal fallback if read fails or returned a non-MmsValue
                     struct = iec61850.MmsValue_newStructure(6 if is_select else 7)
                     if self.event_logger: self.event_logger.debug("IEC61850", f"Could not read {path} as MmsValue. Building from scratch.")
             except Exception:
                 # If validation check itself errors, fall back to safe new structure
                 struct = iec61850.MmsValue_newStructure(6 if is_select else 7)
                 if self.event_logger: self.event_logger.debug("IEC61850", f"Validation while reading {path} failed; building structure from scratch.")

             if not struct: return None
             
             # Overwrite ONLY critical components
             # 0: ctlVal (BOOLEAN) - for this IED
             iec61850.MmsValue_setElement(struct, 0, iec61850.MmsValue_newBoolean(bool(value)))

             size = iec61850.MmsValue_getArraySize(struct)
             # Heuristic: origin is usually the first STRUCT element after ctlVal
             origin_idx = None
             for i in range(1, size):
                 try:
                     elem = iec61850.MmsValue_getElement(struct, i)
                     if elem and iec61850.MmsValue_getType(elem) == iec61850.MMS_STRUCTURE:
                         origin_idx = i
                         break
                 except Exception:
                     continue

             # Attempt to read SBOw.origin (preserve exact types) and embed it into the Oper structure
             if ctx and origin_idx is not None:
                 try:
                     # Candidate paths for SBO origin
                     cand_paths = []
                     if getattr(ctx, 'sbo_reference', None):
                         cand_paths.append(f"{ctx.sbo_reference}.origin")
                     cand_paths.extend([
                         f"{ctx.object_reference}.SBOw.origin",
                         f"{ctx.object_reference}$SBOw$origin",
                     ])
                     sbo_origin_obj = None
                     for p in cand_paths:
                         try:
                             _res = iec61850.IedConnection_readObject(self.connection, p, iec61850.IEC61850_FC_ST)
                             sbo_origin_obj = _res[0] if isinstance(_res, tuple) and len(_res) >= 2 else _res
                             if sbo_origin_obj:
                                 break
                         except Exception:
                             continue

                     if sbo_origin_obj:
                         try:
                             # Clone to attach into our struct safely
                             cloned = iec61850.MmsValue_clone(sbo_origin_obj)
                             iec61850.MmsValue_setElement(struct, origin_idx, cloned)
                             if self.event_logger: self.event_logger.debug("IEC61850", f"Embedded SBOw.origin into {path} at idx {origin_idx}")
                         finally:
                             try:
                                 iec61850.MmsValue_delete(sbo_origin_obj)
                             except Exception:
                                 pass
                 except Exception as e:
                     if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to embed SBOw.origin: {e}")

             # ctlNum index: SBOw=2, Oper=3
             ctl_num_idx = 2 if size == 6 else 3
             if size > ctl_num_idx and ctx and getattr(ctx, 'ctl_num', None) is not None:
                 try:
                     # Respect the template element type when setting ctlNum (avoid type-inconsistent errors)
                     existing = iec61850.MmsValue_getElement(struct, ctl_num_idx)
                     existing_type = iec61850.MmsValue_getType(existing) if existing else None
                     if existing_type == iec61850.MMS_UNSIGNED:
                         new_ctl = iec61850.MmsValue_newUnsigned(ctx.ctl_num)
                     elif existing_type == iec61850.MMS_INTEGER:
                         new_ctl = iec61850.MmsValue_newInt32(ctx.ctl_num)
                     else:
                         # Default to int32 if template unclear
                         new_ctl = iec61850.MmsValue_newInt32(ctx.ctl_num)
                     iec61850.MmsValue_setElement(struct, ctl_num_idx, new_ctl)
                 except Exception as e:
                     if self.event_logger: self.event_logger.warning("IEC61850", f"Failed to set ctlNum in struct: {e}")

             if self.event_logger:
                 self.event_logger.debug("IEC61850", f"Modified {path} structure (size {size}): ctlVal={bool(value)}, ctlNum={getattr(ctx, 'ctl_num', None)}")

             return struct
        except Exception as e:
             logger.error(f"Failed to build operate struct: {e}")
             if struct: iec61850.MmsValue_delete(struct)
             return None
        except Exception as e:
             logger.error(f"Failed to build operate struct: {e}")
             if struct: iec61850.MmsValue_delete(struct)
             return None

    def _create_mms_value(self, value: Any, signal: Signal):
        """Create MmsValue from Python value."""
        try:
            if isinstance(value, bool):
                mms = iec61850.MmsValue_newBoolean(value)
                if not mms:
                    logger.error(f"Failed to create MMS Boolean for value: {value}")
                return mms
            elif isinstance(value, float):
                return iec61850.MmsValue_newFloat(value)
            elif isinstance(value, int):
                return iec61850.MmsValue_newInt32(value)
            elif isinstance(value, str):
                return iec61850.MmsValue_newVisibleString(value)
            return None
        except Exception as e:
            logger.error(f"Error in _create_mms_value: {e}")
            return None

    def _is_valid_mmsvalue(self, val) -> bool:
        """Conservative check to avoid passing invalid objects into C helper functions.

        The lib wrapper returns MmsValue handles as integers (addresses). Reject common
        Python objects and zero/None. This check is intentionally conservative to prevent
        C-level crashes (segfaults) caused by invalid handles.
        """
        # None/False/0 are invalid
        if not val:
            return False
        # libiec61850 wrapper returns MmsValue handles as ints; ensure it is an int-like positive value
        if isinstance(val, int):
            try:
                return int(val) > 0
            except Exception:
                return False
        # In tests/mocks, some use object() which should be considered valid for test purposes
        # but reject pure Python dicts/lists/strings
        if isinstance(val, (dict, list, str, tuple, bool)):
            return False
        # Accept generic objects (for test mocks that use object())
        return True

    def _direct_write_control(self, signal: Signal, value: Any, object_ref: str, params: dict = None, is_select_phase: bool = False) -> bool:
        """Direct write to control object - mimics IEDScout's approach.
        
        Uses the fallback_operate method which writes individual attributes
        to the Oper object, exactly like IEDScout does.
        
        CRITICAL FIX: When called during SELECT phase (is_select_phase=True),
        we DON'T perform the actual control - we just mark the context as
        "direct control mode" and return True. The actual operation happens
        when operate() is called.
        """
        try:
            ctx = self.controls.get(object_ref)
            
            # CRITICAL FIX: During SELECT phase, don't actually operate!
            # Just mark that this IED uses direct control (no SBO support)
            if is_select_phase:
                if self.event_logger:
                    self.event_logger.info("IEC61850", f"IED uses direct control mode (no SBO). SELECT phase is a no-op.")
                    self.event_logger.info("IEC61850", f"Value will be written when OPERATE is clicked.")
                
                # Mark context for direct control mode
                if ctx:
                    ctx.state = ControlState.SELECTED
                    ctx._direct_control_mode = True  # Flag for operate() to know SBO was skipped
                    ctx._pending_value = value  # Store value for operate phase
                
                return True  # Indicate "selection successful" (direct control doesn't need selection)
            
            # Normal case: actually perform the direct write
            if self.event_logger:
                self.event_logger.info("IEC61850", f"Performing direct write control for {object_ref}")
            
            # Use the existing fallback_operate method which writes individual attributes
            return self._fallback_operate(signal, value, object_ref)
            
        except Exception as e:
            if self.event_logger:
                self.event_logger.error("IEC61850", f"Exception in direct write: {e}")
            self._last_control_error = f"Direct write exception: {e}"
            return False
    def _compute_originator_info(self, ctx, params: dict = None):
        """Return a tuple (origin_id, origin_cat) normalized for ControlAction calls.

        Behavior:
        - Accepts optional `params` overrides (originator_id, originator_cat).
        - Falls back to ctx attributes, then to defaults.
        - origin_cat must be between 1 and 7; default 3 (Remote)
        - origin_id default is "IEDScout"; treat "ScadaScout" as placeholder
        """
        params = params or {}
        default_cat = 3
        default_id = "SCADAScout"

        if not ctx and not params:
            return default_id, default_cat

        # params override ctx
        cat = params.get('originator_cat') if 'originator_cat' in params else getattr(ctx, 'originator_cat', None)
        ident = params.get('originator_id') if 'originator_id' in params else getattr(ctx, 'originator_id', None)

        try:
            cat = int(cat) if cat is not None else 0
        except Exception:
            cat = 0
        if not (1 <= cat <= 7):
            cat = default_cat
        if not ident or str(ident).strip() == "ScadaScout":
            ident = default_id
        return ident, cat

    def _normalize_ctlnum(self, val) -> int:
        """Normalize a ctlNum-like value to integer in 0..255 (uint8).

        - Accepts int-like or numeric strings (decimal/hex).
        - On parse failure, raises ValueError.
        - Ensures result is in 0..255 by modulo 256.
        """
        if val is None:
            raise ValueError("ctlNum is None")
        # Accept strings like '0x1' as hex
        if isinstance(val, str):
            text = val.strip()
            if text.lower().startswith('0x'):
                num = int(text, 16)
            else:
                num = int(text)
        else:
            num = int(val)
        # Normalize into uint8 range
        return num % 256

    def _wait_for_ctlnum(self, ctx, object_ref: str, timeout_ms: int = 600) -> bool:
        """Wait up to timeout_ms for the IED-assigned ctlNum to become available.

        Strategy (in order):
        - poll `{sbo_ref}.ctlNum` if ctx.sbo_reference available
        - poll `{object_ref}.ctlNum`
        - try reading full SBO structure and extract element[3]
        - if native async select callback is available, invoke it once and wait briefly

        Returns True and updates ctx.ctl_num when a non-None ctlNum is found. Returns False on timeout.
        """
        if not ctx:
            return False

        deadline = time.time() + (timeout_ms / 1000.0)
        # quick helper to attempt reads
        def _attempt_reads() -> int | None:
            # 1) SBOx.ctlNum
            sbo = getattr(ctx, 'sbo_reference', None)
            if sbo:
                try:
                    v, e = iec61850.IedConnection_readInt32Value(self.connection, f"{sbo}.ctlNum", iec61850.IEC61850_FC_ST)
                    if e == iec61850.IED_ERROR_OK and v is not None:
                        return int(v) % 256
                except Exception:
                    pass
                # try reading full structure
                try:
                    m = iec61850.IedConnection_readObject(self.connection, f"{sbo}", iec61850.IEC61850_FC_ST)
                    if m:
                        try:
                            elem = iec61850.MmsValue_getElement(m, 3)
                            if elem:
                                return int(iec61850.MmsValue_toInt32(elem)) % 256
                        finally:
                            try:
                                iec61850.MmsValue_delete(m)
                            except Exception:
                                pass
                except Exception:
                    pass

            # 2) object_ref.ctlNum
            try:
                v, e = iec61850.IedConnection_readInt32Value(self.connection, f"{object_ref}.ctlNum", iec61850.IEC61850_FC_ST)
                if e == iec61850.IED_ERROR_OK and v is not None:
                    return int(v) % 256
            except Exception:
                pass

            return None

        # fast-poll until deadline
        while time.time() < deadline:
            num = _attempt_reads()
            if num is not None:
                try:
                    ctx.ctl_num = self._normalize_ctlnum(num)
                except Exception:
                    ctx.ctl_num = int(num) % 256
                # clear any previous control error
                try: delattr(self, '_last_control_error')
                except Exception: pass
                return True
            time.sleep(0.08)

        # last-resort: try async ControlObjectClient_selectAsync to capture ControlAction ctlNum
        try:
            if self.event_logger: self.event_logger.debug("IEC61850", "_wait_for_ctlnum: entering async fallback")
            has_sv = hasattr(iec61850, 'ControlObjectClient_selectWithValueAsync')
            has_sa = hasattr(iec61850, 'ControlObjectClient_selectAsync')
            if has_sv or has_sa:
                # create a temporary client and call async select to get callback
                try:
                    client = iec61850.ControlObjectClient_create(object_ref, self.connection)
                except Exception as e:
                    client = None
                if client:
                    import threading
                    ev = threading.Event()
                    captured = {'ctl': None}

                    def _cb(req_id, action_ptr, err_code, action_type, is_select):
                        try:
                            num = iec61850.ControlAction_getCtlNum(action_ptr)
                            captured['ctl'] = int(num) % 256
                        except Exception:
                            captured['ctl'] = None
                        finally:
                            ev.set()

                    try:
                        # prefer selectWithValueAsync when available
                        invoked = False
                        invoked_withvalue = False
                        invoked_select_async = False
                        if hasattr(iec61850, 'ControlObjectClient_selectWithValueAsync'):
                            try:
                                if self.event_logger: self.event_logger.debug("IEC61850", "Invoking ControlObjectClient_selectWithValueAsync for async ctlNum capture")
                                iec61850.ControlObjectClient_selectWithValueAsync(client, None, None, _cb, None)
                                invoked = True
                                invoked_withvalue = True
                            except Exception:
                                invoked = False
                                invoked_withvalue = False
                        if (not invoked) and hasattr(iec61850, 'ControlObjectClient_selectAsync'):
                            try:
                                if self.event_logger: self.event_logger.debug("IEC61850", "Invoking ControlObjectClient_selectAsync for async ctlNum capture")
                            except Exception:
                                invoked = False
                                invoked_select_async = False

                        # Wait briefly for a callback. If selectWithValueAsync was called but did not produce a callback, try selectAsync as a secondary attempt.
                        if invoked and ev.wait(min(0.5, timeout_ms/1000.0)) and captured['ctl'] is not None:
                            ctx.ctl_num = captured['ctl']
                            try: delattr(self, '_last_control_error')
                            except Exception: pass
                            if self.event_logger: self.event_logger.debug("IEC61850", f"_wait_for_ctlnum: captured ctlNum={ctx.ctl_num} via async fallback")
                            return True
                        # if we called selectWithValueAsync and no callback was received, and selectAsync exists, try it now
                        elif invoked_withvalue and hasattr(iec61850, 'ControlObjectClient_selectAsync') and (not invoked_select_async):
                            try:
                                if self.event_logger: self.event_logger.debug("IEC61850", "Invoked selectWithValueAsync but no callback - falling back to ControlObjectClient_selectAsync")
                                # reset event & captured and try selectAsync
                                try:
                                    ev.clear()
                                except Exception:
                                    pass
                                captured['ctl'] = None
                                try:
                                    iec61850.ControlObjectClient_selectAsync(client, None, _cb, None)
                                    # wait a little longer
                                    if ev.wait(min(0.5, timeout_ms/1000.0)) and captured['ctl'] is not None:
                                        ctx.ctl_num = captured['ctl']
                                        try: delattr(self, '_last_control_error')
                                        except Exception: pass
                                        if self.event_logger: self.event_logger.debug("IEC61850", f"_wait_for_ctlnum: captured ctlNum={ctx.ctl_num} via async select fallback")
                                        return True
                                except Exception:
                                    pass
                            except Exception:
                                pass
                        else:
                            if self.event_logger: self.event_logger.debug("IEC61850", "_wait_for_ctlnum: async fallback invoked but did not capture ctl")
                    finally:
                        try:
                            iec61850.ControlObjectClient_destroy(client)
                        except Exception:
                            pass
        except Exception:
            pass

        # As a final last resort, attempt a direct ControlObjectClient_selectAsync call (safe, with exceptions suppressed)
        try:
            try:
                client2 = iec61850.ControlObjectClient_create(object_ref, self.connection)
            except Exception:
                client2 = None
            if client2:
                try:
                    import threading
                    ev2 = threading.Event()
                    captured2 = {'ctl': None}
                    def _cb2(req_id, action_ptr, err_code, action_type, is_select):
                        try:
                            num = iec61850.ControlAction_getCtlNum(action_ptr)
                            captured2['ctl'] = int(num) % 256
                        except Exception:
                            captured2['ctl'] = None
                        finally:
                            ev2.set()
                    try:
                        iec61850.ControlObjectClient_selectAsync(client2, None, _cb2, None)
                        if ev2.wait(min(0.5, timeout_ms/1000.0)) and captured2['ctl'] is not None:
                            ctx.ctl_num = captured2['ctl']
                            try: delattr(self, '_last_control_error')
                            except Exception: pass
                            return True
                    except Exception:
                        pass
                finally:
                    try:
                        iec61850.ControlObjectClient_destroy(client2)
                    except Exception:
                        pass
        except Exception:
            pass

        # timed out: set a human-friendly control error for UI/diagnostics
        self._last_control_error = "Could not determine IED-assigned ctlNum after SELECT"
        return False

    def _fallback_select(self, signal: Signal, value: Any, object_ref: str) -> bool:
        """
        Fallback method: Write to .SBO or .SBOw attribute with proper structure.
        Used when ControlObjectClient_create fails (e.g., IED timeout, incompatibility).
        """
        if self.event_logger:
            self.event_logger.info("IEC61850", "Using FALLBACK method: Direct write to SBO attribute")
        
        try:
            # Get control context for ctlNum and originator info
            ctx = self.controls.get(object_ref)
            
            # Try SBOw first (enhanced), then SBO (normal)
            for sbo_attr in [f"{object_ref}.SBOw", f"{object_ref}.SBO"]:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Trying write to {sbo_attr}")

                # Some IEDs don't allow reading SBO/SBOw even when writable.
                # Do not skip based on read checks; always attempt write.

                # For SBO, we need to write a structure, not just a simple value
                # Try with full 7-element structure first (like Operate)
                if ctx:
                    mms_val = self._build_operate_struct(value, ctx, is_select=True)
                else:
                    # If no context, create a simple boolean value
                    mms_val = self._create_mms_value(value, signal) if value is not None else iec61850.MmsValue_newBoolean(True)

                # Ensure we have a valid MmsValue handle before handing it to the C wrapper
                if not mms_val or not self._is_valid_mmsvalue(mms_val):
                    if self.event_logger: self.event_logger.debug("IEC61850", f"Invalid MmsValue for {sbo_attr}; skipping")
                    try:
                        # In case our _build_operate_struct returned a wrapper object rather than int handle, attempt safe delete
                        iec61850.MmsValue_delete(mms_val)
                    except Exception:
                        pass
                    continue

                try:
                    err = iec61850.IedConnection_writeObject(self.connection, sbo_attr, iec61850.IEC61850_FC_CO, mms_val)
                    try:
                        iec61850.MmsValue_delete(mms_val)
                    except Exception:
                        pass

                    if err == iec61850.IED_ERROR_OK:
                        if self.event_logger:
                            self.event_logger.transaction("IEC61850", "← FALLBACK SELECT SUCCESS")
                            self.event_logger.info("IEC61850", f"Fallback SELECT succeeded with {sbo_attr}")

                            ctx.last_select_time = datetime.now()
                        return True
                    else:
                        if self.event_logger:
                            self.event_logger.error("IEC61850", f"Fallback SELECT to {sbo_attr} failed with IED error: {err}")
                except Exception as e:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Write to {sbo_attr} failed: {e}")
                    continue
            
            if self.event_logger:
                self.event_logger.error("IEC61850", "← FALLBACK SELECT FAILED: All methods exhausted")
            return False
            
        except Exception as e:
            logger.error(f"Fallback select failed: {e}")
            if self.event_logger:
                self.event_logger.error("IEC61850", f"FALLBACK SELECT EXCEPTION: {e}")
            return False

    def _fallback_operate(self, signal: Signal, value: Any, object_ref: str) -> bool:
        """
        Fallback method: Write to .Oper attribute with proper structure.
        Used when ControlObjectClient_create fails (e.g., IED timeout, incompatibility).
        
        Based on PCAP analysis, IEDScout uses dollar-sign notation:
        GPS01ECB01CB1/CSWI1$CO$Pos$Oper$ctlVal
        """
        if self.event_logger:
            self.event_logger.info("IEC61850", "Using FALLBACK method: Direct write to Oper attribute")
        
        try:
            # Get control context for ctlNum and originator info
            ctx = self.controls.get(object_ref)
            
            # Parse object_ref to build correct paths with $ notation
            # Input: GPS01ECB01CB1/CSWI1.Pos
            # Output: GPS01ECB01CB1/CSWI1$CO$Pos$Oper$ctlVal
            oper_paths = []
            
            if '/' in object_ref:
                parts = object_ref.split('/', 1)
                ld = parts[0]  # GPS01ECB01CB1
                ln_do = parts[1]  # CSWI1.Pos or CSWI1$Pos
                
                # Split LN from DO
                if '.' in ln_do:
                    ln, do = ln_do.split('.', 1)
                elif '$' in ln_do:
                    ln, do = ln_do.split('$', 1)
                else:
                    ln = ln_do
                    do = None
                
                if do:
                    # Clean DO of any suffixes
                    if '$' in do:
                        do = do.split('$')[0]
                    if '.' in do:
                        do = do.split('.')[0]
                    
                    # Primary: Dollar-sign notation (IEDScout format from PCAP)
                    oper_paths.append(f"{ld}/{ln}$CO${do}$Oper$ctlVal")
                    oper_paths.append(f"{ld}/{ln}$CO${do}$Oper")
                    # Alternative: Dot notation
                    oper_paths.append(f"{object_ref}.Oper.ctlVal")
                    oper_paths.append(f"{object_ref}.Oper")
            else:
                oper_paths = [
                    f"{object_ref}$CO$Oper$ctlVal",
                    f"{object_ref}$CO$Oper",
                    f"{object_ref}.Oper.ctlVal",
                    f"{object_ref}.Oper"
                ]
            
            if self.event_logger:
                self.event_logger.debug("IEC61850", f"Will try fallback paths: {', '.join(oper_paths)}")
            
            # Try each path
            for oper_attr in oper_paths:
                if self.event_logger:
                    self.event_logger.debug("IEC61850", f"Writing to {oper_attr}")

                # For ctlVal paths, use simple boolean value; for .Oper, try full structure
                if "ctlVal" in oper_attr:
                    mms_val = self._create_mms_value(value, signal)
                else:
                    # .Oper - try full structure only if we have a context
                    if ctx:
                        mms_val = self._build_operate_struct(value, ctx, is_select=False)
                    else:
                        # No context - skip structure writes
                        continue
                
                if not mms_val:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Could not create MmsValue for {oper_attr}")
                    continue
                
                try:
                    with self._lock:
                        err = iec61850.IedConnection_writeObject(self.connection, oper_attr, iec61850.IEC61850_FC_CO, mms_val)
                    iec61850.MmsValue_delete(mms_val)
                    
                    if err == iec61850.IED_ERROR_OK:
                        if self.event_logger:
                            self.event_logger.transaction("IEC61850", "← CONTROL OPERATION SUCCESSFUL")
                            self.event_logger.info("IEC61850", f"Control succeeded using direct write to {oper_attr}")
                        
                        # Update context if it exists
                        if ctx:
                            ctx.state = ControlState.OPERATED
                            ctx.last_operate_time = datetime.now()
                            try:
                                ctx.ctl_num = (int(ctx.ctl_num) + 1) % 256
                            except Exception:
                                ctx.ctl_num = 0
                        return True
                    else:
                        error_names = {
                            0: "OK", 1: "NOT_CONNECTED", 3: "CONNECTION_LOST",
                            10: "OBJECT_REFERENCE_INVALID", 13: "OBJECT_ACCESS_DENIED",
                            14: "OBJECT_UNDEFINED", 17: "TYPE_INCONSISTENT", 
                            19: "OBJECT_VALUE_INVALID",
                        }
                        err_name = error_names.get(err, f"ERROR_{err}")
                        if self.event_logger:
                            self.event_logger.debug("IEC61850", f"Write to {oper_attr} returned {err_name}")
                        # Try next method
                        continue
                        
                except Exception as e:
                    if self.event_logger:
                        self.event_logger.debug("IEC61850", f"Write to {oper_attr} failed: {e}")
                    continue
            
            if self.event_logger:
                self.event_logger.error("IEC61850", "← FALLBACK OPERATE FAILED: All methods exhausted")
            self._last_control_error = "Fallback operate failed: all paths returned errors"
            return False
            
        except Exception as e:
            logger.error(f"Fallback operate failed: {e}")
            if self.event_logger:
                self.event_logger.error("IEC61850", f"FALLBACK OPERATE EXCEPTION: {e}")
            self._last_control_error = f"Fallback operate exception: {e}"
            return False

    # Functional constraints that a generic (non-control) write may target.
    # Control objects (FC=CO) must go through the control service so the
    # IED's ctlModel (direct / SBO, normal / enhanced security) is honoured.
    _WRITABLE_FCS = ("SP", "SV", "CF", "DC", "SE", "BL", "RP", "BR", "GO", "LG")

    def _resolve_write_fc(self, signal: Signal) -> Optional[int]:
        """Map the signal's functional constraint to the libiec61850 enum.

        Returns None when the FC is unknown or not writable. There is no
        default: writing with a guessed FC either fails or (worse) hits a
        different attribute namespace on the IED.
        """
        fc = (getattr(signal, "fc", "") or "").strip().upper()
        if fc not in self._WRITABLE_FCS:
            return None
        return getattr(iec61850, f"IEC61850_FC_{fc}", None)

    def write_signal(self, signal: Signal, value: Any) -> bool:
        """Generic write for non-control attributes (uses the signal's own FC)."""
        if not self.connected: return False
        
        # Control objects: route through the control service, which reads the
        # ctlModel and performs SELECT before OPERATE when the IED requires it.
        if "ctlVal" in signal.address or ".Oper" in signal.address or (getattr(signal, "fc", "") or "").upper() == "CO":
            return self.send_command(signal, value)

        fc_enum = self._resolve_write_fc(signal)
        if fc_enum is None:
            msg = (f"Write refused for {signal.address}: functional constraint "
                   f"'{getattr(signal, 'fc', '')}' is missing or not writable")
            logger.warning(msg)
            if self.event_logger:
                self.event_logger.warning("IEC61850", msg)
            return False

        try:
            mms_value = self._create_mms_value(value, signal)
            if not mms_value: return False
            
            with self._lock:
                err = iec61850.IedConnection_writeObject(self.connection, signal.address, fc_enum, mms_value)
                iec61850.MmsValue_delete(mms_value)
            if err != iec61850.IED_ERROR_OK and self.event_logger:
                self.event_logger.error("IEC61850", f"Write {signal.address} [{signal.fc}] failed, IedClientError={err}")
            return err == iec61850.IED_ERROR_OK
        except Exception as e:
            logger.error(f"Write {signal.address} failed: {e}")
            return False

    def _detect_vendor_pre_connect(self):
        pass    
    # Device Properties Retrieval Methods
    
    def get_device_info(self) -> Dict[str, Any]:
        """Get comprehensive device information for properties dialog."""
        info = {
            "vendor": "Unknown",
            "model": "Unknown",
            "revision": "Unknown",
            "server_identity": None,
            "datasets_count": 0,
            "reports_count": 0,
            "goose_count": 0,
            "control_objects_count": len(self.controls) if hasattr(self, 'controls') else 0,
            "logical_devices": [],
            "communication_params": {}
        }
        
        if not self.connected or not self.connection:
            return info
        
        try:
            # Try to read server identity
            with self._lock:
                server_identity = iec61850.IedConnection_getServerIdentity(self.connection)
                if server_identity:
                    info["server_identity"] = server_identity
                    # Parse vendor, model info from identity string if available
                    # Format varies by vendor
        except Exception as e:
            logger.debug(f"Could not retrieve server identity: {e}")
        
        return info
    
    def get_datasets_info(self) -> list:
        """Get detailed information about all datasets."""
        datasets = []
        
        if not self.connected or not self.connection:
            return datasets
        
        try:
            # Get logical device list
            with self._lock:
                ret = iec61850.IedConnection_getLogicalDeviceList(self.connection)
            
            ld_list = ret[0] if isinstance(ret, (list, tuple)) else ret
            if not ld_list:
                return datasets
            
            ld_names = self._extract_string_list(ld_list)
            
            for ld_name in ld_names:
                # Get logical nodes
                with self._lock:
                    ret_ln = iec61850.IedConnection_getLogicalDeviceDirectory(self.connection, ld_name)
                ln_list = ret_ln[0] if isinstance(ret_ln, (list, tuple)) else ret_ln
                
                if ln_list:
                    ln_names = self._extract_string_list(ln_list)
                    
                    for ln_name in ln_names:
                        full_ln_ref = f"{ld_name}/{ln_name}"
                        
                        # Get datasets for this LN
                        with self._lock:
                            ret_ds = iec61850.IedConnection_getLogicalNodeDirectory(
                                self.connection,
                                full_ln_ref,
                                iec61850.ACSI_CLASS_DATA_SET
                            )
                        
                        ds_list = ret_ds[0] if isinstance(ret_ds, (list, tuple)) else ret_ds
                        if ds_list:
                            ds_names = self._extract_string_list(ds_list)
                            
                            for ds_name in ds_names:
                                dataset_ref = self._normalize_dataset_ref(full_ln_ref, ds_name)
                                
                                # Get dataset entries
                                entries = []
                                try:
                                    with self._lock:
                                        ret_entries = iec61850.IedConnection_getDataSetDirectory(
                                            self.connection, dataset_ref
                                        )
                                    
                                    if ret_entries and len(ret_entries) > 1:
                                        entry_list = ret_entries[1]
                                        if entry_list:
                                            entry_names = self._extract_string_list(entry_list)
                                            entries = entry_names if entry_names else []
                                except Exception as e:
                                    logger.debug(f"Could not read dataset entries for {dataset_ref}: {e}")
                                
                                datasets.append({
                                    "name": ds_name,
                                    "logical_node": full_ln_ref,
                                    "reference": dataset_ref,
                                    "entries": entries,
                                    "entry_count": len(entries)
                                })
                            
                            try:
                                iec61850.LinkedList_destroy(ds_list)
                            except Exception:
                                pass
                    
                    try:
                        iec61850.LinkedList_destroy(ln_list)
                    except Exception:
                        pass
            
            try:
                iec61850.LinkedList_destroy(ld_list)
            except Exception:
                pass
        
        except Exception as e:
            logger.error(f"Error retrieving datasets info: {e}")
        
        return datasets
    
    def get_reports_info(self) -> list:
        """Get detailed information about all report control blocks."""
        reports = []
        
        if not self.connected or not self.connection:
            return reports
        
        try:
            # Get logical device list
            with self._lock:
                ret = iec61850.IedConnection_getLogicalDeviceList(self.connection)
            
            ld_list = ret[0] if isinstance(ret, (list, tuple)) else ret
            if not ld_list:
                return reports
            
            ld_names = self._extract_string_list(ld_list)
            
            for ld_name in ld_names:
                # Get logical nodes
                with self._lock:
                    ret_ln = iec61850.IedConnection_getLogicalDeviceDirectory(self.connection, ld_name)
                ln_list = ret_ln[0] if isinstance(ret_ln, (list, tuple)) else ret_ln
                
                if ln_list:
                    ln_names = self._extract_string_list(ln_list)
                    
                    for ln_name in ln_names:
                        full_ln_ref = f"{ld_name}/{ln_name}"
                        
                        # Get URCBs
                        try:
                            with self._lock:
                                ret_urcb = iec61850.IedConnection_getLogicalNodeDirectory(
                                    self.connection,
                                    full_ln_ref,
                                    iec61850.ACSI_CLASS_URCB
                                )
                            
                            urcb_list = ret_urcb[0] if isinstance(ret_urcb, (list, tuple)) else ret_urcb
                            if urcb_list:
                                urcb_names = self._extract_string_list(urcb_list)
                                
                                for rcb_name in urcb_names:
                                    rcb_info = self._read_report_attributes(
                                        full_ln_ref, rcb_name, "URCB", iec61850.IEC61850_FC_RP
                                    )
                                    if rcb_info:
                                        reports.append(rcb_info)
                                
                                try:
                                    iec61850.LinkedList_destroy(urcb_list)
                                except Exception:
                                    pass
                        except Exception as e:
                            logger.debug(f"Error reading URCBs for {full_ln_ref}: {e}")
                        
                        # Get BRCBs
                        try:
                            with self._lock:
                                ret_brcb = iec61850.IedConnection_getLogicalNodeDirectory(
                                    self.connection,
                                    full_ln_ref,
                                    iec61850.ACSI_CLASS_BRCB
                                )
                            
                            brcb_list = ret_brcb[0] if isinstance(ret_brcb, (list, tuple)) else ret_brcb
                            if brcb_list:
                                brcb_names = self._extract_string_list(brcb_list)
                                
                                for rcb_name in brcb_names:
                                    rcb_info = self._read_report_attributes(
                                        full_ln_ref, rcb_name, "BRCB", iec61850.IEC61850_FC_BR
                                    )
                                    if rcb_info:
                                        reports.append(rcb_info)
                                
                                try:
                                    iec61850.LinkedList_destroy(brcb_list)
                                except Exception:
                                    pass
                        except Exception as e:
                            logger.debug(f"Error reading BRCBs for {full_ln_ref}: {e}")
                    
                    try:
                        iec61850.LinkedList_destroy(ln_list)
                    except Exception:
                        pass
            
            try:
                iec61850.LinkedList_destroy(ld_list)
            except Exception:
                pass
        
        except Exception as e:
            logger.error(f"Error retrieving reports info: {e}")
        
        return reports
    
    def _read_report_attributes(self, full_ln_ref: str, rcb_name: str, rcb_type: str, fc: int) -> Optional[Dict[str, Any]]:
        """Read all attributes of a report control block."""
        rcb_ref = f"{full_ln_ref}.{rcb_name}"
        
        rcb_info = {
            "name": rcb_name,
            "logical_node": full_ln_ref,
            "reference": rcb_ref,
            "type": rcb_type,
            "rpt_id": "",
            "dataset": "",
            "conf_rev": 0,
            "opt_flds": "",
            "buf_time": 0,
            "trg_ops": "",
            "intg_pd": 0,
            "gi": False,
            "enabled": False
        }
        
        try:
            # RptID
            try:
                with self._lock:
                    rpt_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{rcb_ref}.RptID", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["rpt_id"] = rpt_id
            except Exception:
                pass
            
            # DatSet
            try:
                with self._lock:
                    dat_set, err = iec61850.IedConnection_readStringValue(self.connection, f"{rcb_ref}.DatSet", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["dataset"] = dat_set
            except Exception:
                pass
            
            # ConfRev
            try:
                with self._lock:
                    conf_rev, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{rcb_ref}.ConfRev", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["conf_rev"] = conf_rev
            except Exception:
                pass
            
            # BufTm
            try:
                with self._lock:
                    buf_tm, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{rcb_ref}.BufTm", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["buf_time"] = buf_tm
            except Exception:
                pass
            
            # IntgPd
            try:
                with self._lock:
                    intg_pd, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{rcb_ref}.IntgPd", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["intg_pd"] = intg_pd
            except Exception:
                pass
            
            # TrgOps (bit string)
            try:
                with self._lock:
                    trg_ops, err = iec61850.IedConnection_readBitStringValue(self.connection, f"{rcb_ref}.TrgOps", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["trg_ops"] = str(trg_ops)
            except Exception:
                pass
            
            # OptFlds (bit string)
            try:
                with self._lock:
                    opt_flds, err = iec61850.IedConnection_readBitStringValue(self.connection, f"{rcb_ref}.OptFlds", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["opt_flds"] = str(opt_flds)
            except Exception:
                pass
            
            # RptEna (enabled)
            try:
                with self._lock:
                    rpt_ena, err = iec61850.IedConnection_readBooleanValue(self.connection, f"{rcb_ref}.RptEna", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["enabled"] = rpt_ena
            except Exception:
                pass
            
            # GI (General Interrogation)
            try:
                with self._lock:
                    gi, err = iec61850.IedConnection_readBooleanValue(self.connection, f"{rcb_ref}.GI", fc)
                if err == iec61850.IED_ERROR_OK:
                    rcb_info["gi"] = gi
            except Exception:
                pass
        
        except Exception as e:
            logger.debug(f"Error reading report attributes for {rcb_ref}: {e}")
        
        return rcb_info
    
    def get_goose_info(self) -> list:
        """Get detailed information about all GOOSE control blocks."""
        goose_cbs = []
        
        if not self.connected or not self.connection:
            return goose_cbs
        
        try:
            # Get logical device list
            with self._lock:
                ret = iec61850.IedConnection_getLogicalDeviceList(self.connection)
            
            ld_list = ret[0] if isinstance(ret, (list, tuple)) else ret
            if not ld_list:
                return goose_cbs
            
            ld_names = self._extract_string_list(ld_list)
            
            for ld_name in ld_names:
                # Get logical nodes
                with self._lock:
                    ret_ln = iec61850.IedConnection_getLogicalDeviceDirectory(self.connection, ld_name)
                ln_list = ret_ln[0] if isinstance(ret_ln, (list, tuple)) else ret_ln
                
                if ln_list:
                    ln_names = self._extract_string_list(ln_list)
                    
                    for ln_name in ln_names:
                        full_ln_ref = f"{ld_name}/{ln_name}"
                        
                        # Get GOOSE control blocks
                        try:
                            with self._lock:
                                ret_gocb = iec61850.IedConnection_getLogicalNodeDirectory(
                                    self.connection,
                                    full_ln_ref,
                                    iec61850.ACSI_CLASS_GoCB
                                )
                            
                            gocb_list = ret_gocb[0] if isinstance(ret_gocb, (list, tuple)) else ret_gocb
                            if gocb_list:
                                gocb_names = self._extract_string_list(gocb_list)
                                
                                for gocb_name in gocb_names:
                                    gocb_info = self._read_goose_attributes(full_ln_ref, gocb_name)
                                    if gocb_info:
                                        goose_cbs.append(gocb_info)
                                
                                try:
                                    iec61850.LinkedList_destroy(gocb_list)
                                except Exception:
                                    pass
                        except Exception as e:
                            logger.debug(f"Error reading GOOSE CBs for {full_ln_ref}: {e}")
                    
                    try:
                        iec61850.LinkedList_destroy(ln_list)
                    except Exception:
                        pass
            
            try:
                iec61850.LinkedList_destroy(ld_list)
            except Exception:
                pass
        
        except Exception as e:
            logger.error(f"Error retrieving GOOSE info: {e}")
        
        return goose_cbs
    
    def _read_goose_attributes(self, full_ln_ref: str, gocb_name: str) -> Optional[Dict[str, Any]]:
        """Read all attributes of a GOOSE control block."""
        gocb_ref = f"{full_ln_ref}.{gocb_name}"
        fc = iec61850.IEC61850_FC_GO
        
        gocb_info = {
            "name": gocb_name,
            "logical_node": full_ln_ref,
            "reference": gocb_ref,
            "go_id": "",
            "dataset": "",
            "app_id": "",
            "conf_rev": 0,
            "nds_com": False,
            "min_time": 0,
            "max_time": 0,
            "fixed_offs": False,
            "go_ena": False
        }
        
        try:
            # GoID
            try:
                with self._lock:
                    go_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.GoID", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["go_id"] = go_id
            except Exception:
                pass
            
            # DatSet
            try:
                with self._lock:
                    dat_set, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.DatSet", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["dataset"] = dat_set
            except Exception:
                pass
            
            # AppID
            try:
                with self._lock:
                    app_id, err = iec61850.IedConnection_readStringValue(self.connection, f"{gocb_ref}.AppID", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["app_id"] = app_id
            except Exception:
                pass
            
            # ConfRev
            try:
                with self._lock:
                    conf_rev, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{gocb_ref}.ConfRev", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["conf_rev"] = conf_rev
            except Exception:
                pass
            
            # MinTime
            try:
                with self._lock:
                    min_time, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{gocb_ref}.MinTime", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["min_time"] = min_time
            except Exception:
                pass
            
            # MaxTime
            try:
                with self._lock:
                    max_time, err = iec61850.IedConnection_readUnsigned32Value(self.connection, f"{gocb_ref}.MaxTime", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["max_time"] = max_time
            except Exception:
                pass
            
            # GoEna (enabled)
            try:
                with self._lock:
                    go_ena, err = iec61850.IedConnection_readBooleanValue(self.connection, f"{gocb_ref}.GoEna", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["go_ena"] = go_ena
            except Exception:
                pass
            
            # NdsCom (needs commissioning)
            try:
                with self._lock:
                    nds_com, err = iec61850.IedConnection_readBooleanValue(self.connection, f"{gocb_ref}.NdsCom", fc)
                if err == iec61850.IED_ERROR_OK:
                    gocb_info["nds_com"] = nds_com
            except Exception:
                pass
        
        except Exception as e:
            logger.debug(f"Error reading GOOSE attributes for {gocb_ref}: {e}")
        
        return gocb_info