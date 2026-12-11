# app/pts/pts_analyze_dyntrace.py

import io
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Dict, Any, List, Tuple

import numpy as np
from azure.storage.blob.aio import BlobServiceClient
from azure.core.exceptions import ResourceNotFoundError

import logging

logger = logging.getLogger(__name__)

# Ensure local pts_analysis modules can resolve both package and bare imports
# used inside legacy analyzers (e.g. `from parsers...`).
_PTS_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _PTS_DIR.parents[1]
for _p in (str(_PROJECT_ROOT), str(_PTS_DIR), str(_PTS_DIR / "pts_analysis")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

# ---------- Low-level blob helper ----------

async def _read_json_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
) -> Dict[str, Any] | None:
    """
    Safely download a JSON blob from Azure Blob Storage and parse it.

    Returns:
        dict if successful, None if blob missing or invalid JSON.
    """
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(blob_name)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("Dynatrace blob not found: %s", blob_name)
            return None

        stream = io.BytesIO(await downloader.readall())
        try:
            data = json.load(stream)
        except json.JSONDecodeError:
            logger.warning("Dynatrace blob is not valid JSON: %s", blob_name)
            return None

        return data
    except Exception as e:
        logger.error("Error reading Dynatrace blob %s: %s", blob_name, e)
        return None
    finally:
        await blob_service_client.close()


# ---------- Mapping extraction (async, blob-based) ----------async def build_mappings_async(
async def build_mappings_async(
    connection_string: str,
    container_name: str,
    mapping_blob_name: str,
) -> Tuple[Dict[str, str], Dict[str, str], Dict[str, str]]:
    """
    Parse a Dynatrace mapping text/JSON blob to build:
      - host_to_display: HOST-* -> displayName (from service displayName)
      - instance_to_host: PROCESS_GROUP_INSTANCE-* -> HOST-*
      - instance_to_display: PROCESS_GROUP_INSTANCE-* -> displayName

    mapping_blob_name must be the full blob name, e.g.:
      "pts/<session_id>/dynatrace/Service_ID_to_Service_Name_Mapping.txt"
    """
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    host_to_display: Dict[str, str] = {}
    instance_to_host: Dict[str, str] = {}
    instance_to_display: Dict[str, str] = {}

    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(mapping_blob_name)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("Mapping blob not found: %s", mapping_blob_name)
            return host_to_display, instance_to_host, instance_to_display

        content = (await downloader.readall()).decode("utf-8")
        
        # Try to parse as JSON first
        try:
            data = json.loads(content)
            
            # Process entities to build mappings
            for entity in data.get("entities", []):
                entity_type = entity.get("type", "")
                
                # For SERVICE entities, map hosts and instances to service displayName
                if entity_type == "SERVICE":
                    display_name = entity.get("displayName", "")
                    from_relationships = entity.get("fromRelationships", {})
                    
                    # Get all hosts this service runs on
                    runs_on_host = from_relationships.get("runsOnHost", [])
                    host_ids = [host_rel.get("id", "") for host_rel in runs_on_host 
                               if host_rel.get("id", "").startswith("HOST-")]
                    
                    # Get all process group instances this service runs on
                    runs_on_pgi = from_relationships.get("runsOnProcessGroupInstance", [])
                    instance_ids = [pgi_rel.get("id", "") for pgi_rel in runs_on_pgi 
                                   if pgi_rel.get("id", "").startswith("PROCESS_GROUP_INSTANCE-")]
                    
                    # Map each host to the service display name (first service wins)
                    for host_id in host_ids:
                        if host_id and host_id not in host_to_display:
                            host_to_display[host_id] = display_name
                    
                    # Map each instance to the service display name
                    for instance_id in instance_ids:
                        if instance_id and instance_id not in instance_to_display:
                            instance_to_display[instance_id] = display_name
                    
                    # Map each instance to its hosts (many-to-many relationship)
                    # Since instances can run on multiple hosts, we'll map each instance
                    # to the first host in the list (or we could pick one strategically)
                    if instance_ids and host_ids:
                        # Distribute instances across hosts evenly
                        for i, instance_id in enumerate(instance_ids):
                            if instance_id and instance_id not in instance_to_host:
                                # Round-robin distribution across available hosts
                                host_id = host_ids[i % len(host_ids)]
                                instance_to_host[instance_id] = host_id
                
                # For HOST entities (from HostName_to_ServerName_Mapping.txt)
                elif entity_type == "HOST":
                    entity_id = entity.get("entityId", "")
                    display_name = entity.get("displayName", "")
                    if entity_id.startswith("HOST-") and display_name:
                        # Only override if not already set by service mapping
                        if entity_id not in host_to_display:
                            host_to_display[entity_id] = display_name
                
                # For PROCESS_GROUP_INSTANCE entities
                elif entity_type == "PROCESS_GROUP_INSTANCE":
                    entity_id = entity.get("entityId", "")
                    display_name = entity.get("displayName", "")
                    
                    if entity_id.startswith("PROCESS_GROUP_INSTANCE-"):
                        # Set display name if not already set
                        if display_name and entity_id not in instance_to_display:
                            instance_to_display[entity_id] = display_name
                        
                        # Map instance to host from relationships
                        from_relationships = entity.get("fromRelationships", {})
                        is_instance_of = from_relationships.get("isInstanceOf", [])
                        runs_on = from_relationships.get("runsOn", [])
                        
                        # Try to find the host this instance runs on
                        for rel in runs_on:
                            host_id = rel.get("id", "")
                            if host_id.startswith("HOST-") and entity_id not in instance_to_host:
                                instance_to_host[entity_id] = host_id
                                break
            
            logger.info("Parsed mappings as JSON: hosts=%d, instances=%d, host-instance=%d", 
                       len(host_to_display), len(instance_to_display), len(instance_to_host))
            return host_to_display, instance_to_host, instance_to_display
            
        except json.JSONDecodeError:
            # Fall back to line-by-line regex parsing
            logger.info("JSON parse failed, using line-by-line regex parsing")
            pass

        # Line-by-line parsing (original logic) - keep as fallback
        lines = content.splitlines()
        current_display: str | None = None
        current_host: str | None = None
        current_instance: str | None = None

        for line in lines:
            display_match = re.search(r'"displayName"\s*:\s*"([^"]+)"', line)
            if display_match:
                current_display = display_match.group(1)

            host_match = re.search(r'"id"\s*:\s*"(HOST-[A-Z0-9]+)"', line)
            if host_match:
                current_host = host_match.group(1)
                if current_display:
                    host_to_display[current_host] = current_display

            instance_match = re.search(r'"id"\s*:\s*"(PROCESS_GROUP_INSTANCE-[A-Z0-9]+)"', line)
            if instance_match:
                current_instance = instance_match.group(1)
                if current_host:
                    instance_to_host[current_instance] = current_host
                if current_display:
                    instance_to_display[current_instance] = current_display

        logger.info("Parsed mappings line-by-line: hosts=%d, instances=%d, host-instance=%d", 
                   len(host_to_display), len(instance_to_display), len(instance_to_host))

    except Exception as e:
        logger.error("Error building mappings from %s: %s", mapping_blob_name, e)
    finally:
        await blob_service_client.close()

    return host_to_display, instance_to_host, instance_to_display
  
# ---------- JSON helpers for specific Dynatrace files ----------

async def parse_host_name_mapping_async(
    connection_string: str,
    container_name: str,
    hostname_blob: str,
) -> Dict[str, str]:
    """
    Blob version of parse_host_name_mapping(hostname_file).

    hostname_blob: e.g. "pts/<session_id>/dynatrace/HostName_to_ServerName_Mapping.txt"
    """
    data = await _read_json_blob(connection_string, container_name, hostname_blob)
    if not data:
        return {}

    host_id_to_server: Dict[str, str] = {}
    for entity in data.get("entities", []):
        host_id = entity.get("entityId")
        name = entity.get("displayName")
        if host_id and name:
            host_id_to_server[host_id] = name
    return host_id_to_server


async def parse_service_response_times_async(
    connection_string: str,
    container_name: str,
    response_blob: str,
) -> Dict[str, float]:
    """
    Blob version of parse_service_response_times(response_file).

    response_blob: e.g. "pts/<session_id>/dynatrace/Services_Response_Times_In_Microseconds.txt"
    """
    data = await _read_json_blob(connection_string, container_name, response_blob)
    if not data:
        return {}

    service_response: Dict[str, float] = {}
    for result in data.get("result", []):
        for entry in result.get("data", []):
            service_id = (entry.get("dimensionMap") or {}).get("dt.entity.service")
            values = entry.get("values", [])
            if service_id and values:
                avg_response = float(sum(values) / len(values))
                service_response[service_id] = avg_response
    return service_response


async def extract_memory_total_async(
    connection_string: str,
    container_name: str,
    memory_total_blob: str,
) -> Dict[str, float]:
    """
    Blob version of extract_memory_total(total_file).

    memory_total_blob: e.g. "pts/<session_id>/dynatrace/Host_MemoryTotal_In_Bytes.txt"
    """
    import statistics

    data = await _read_json_blob(connection_string, container_name, memory_total_blob)
    if not data:
        return {}

    total_map: Dict[str, float] = {}
    for result in data.get("result", []):
        for entry in result.get("data", []):
            host_id = (entry.get("dimensionMap") or {}).get("dt.entity.host")
            values = entry.get("values", [])
            if host_id and values:
                median_total_value = float(statistics.median(values))
                total_map[host_id] = median_total_value
    return total_map


async def extract_memory_usage_async(
    connection_string: str,
    container_name: str,
    memory_blob: str,
    host_to_display: Dict[str, str],
    instance_to_host: Dict[str, str],
    instance_to_display: Dict[str, str],
) -> Dict[Tuple[str, str | None, str], float]:
    """
    Blob version of extract_memory_usage(memory_file, ...).

    memory_blob: e.g. "pts/<session_id>/dynatrace/Host_MemoryUsed_In_Bytes.txt"
    Returns:
        memory_map[(host_id, instance_id_or_None, display_name)] = median_memory_bytes
    """
    import statistics

    data = await _read_json_blob(connection_string, container_name, memory_blob)
    if not data:
        return {}

    memory_map: Dict[Tuple[str, str | None, str], float] = {}
    for result in data.get("result", []):
        for entry in result.get("data", []):
            host_id = (entry.get("dimensionMap") or {}).get("dt.entity.host")
            values = entry.get("values", [])
            if host_id and values:
                median_memory_value = float(statistics.median(values))
                display_name = host_to_display.get(host_id, "Unknown")
                instances = [inst for inst, h in instance_to_host.items() if h == host_id]

                if instances:
                    for inst in instances:
                        inst_display = instance_to_display.get(inst, display_name)
                        memory_map[(host_id, inst, inst_display)] = median_memory_value
                else:
                    memory_map[(host_id, None, display_name)] = median_memory_value

    return memory_map


async def extract_cpu_usage_async(
    connection_string: str,
    container_name: str,
    cpu_blob: str,
    host_to_display: Dict[str, str],
    instance_to_host: Dict[str, str],
    instance_to_display: Dict[str, str],
) -> List[Tuple[str, str | None, str, str]]:
    """
    Blob version of extract_cpu_usage(cpu_file, ...).

    cpu_blob: e.g. "pts/<session_id>/dynatrace/Host_CPUUsed_In_Percentage.txt"
    Returns:
        List of (host_id, instance_id_or_None, display_name, cpu_value_str)
    """
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    results: List[Tuple[str, str | None, str, str]] = []

    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(cpu_blob)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("CPU blob not found: %s", cpu_blob)
            return results

        lines = (await downloader.readall()).decode("utf-8").splitlines()

        current_host: str | None = None
        cpu_value: str | None = None

        for line in lines:
            host_match = re.search(r'"dt.entity.host":\s*"(HOST-[A-Z0-9]+)"', line)
            if host_match:
                current_host = host_match.group(1)

            cpu_match = re.search(r"(\d+\.\d+)", line)
            if cpu_match and current_host:
                cpu_value = cpu_match.group(1)
                display_name = host_to_display.get(current_host, "Unknown")
                instances = [inst for inst, h in instance_to_host.items() if h == current_host]

                if instances:
                    for inst in instances:
                        inst_display = instance_to_display.get(inst, display_name)
                        results.append((current_host, inst, inst_display, cpu_value))
                else:
                    results.append((current_host, None, display_name, cpu_value))

                current_host = None
                cpu_value = None

    except Exception as e:
        logger.error("Error extracting CPU usage from %s: %s", cpu_blob, e)
    finally:
        await blob_service_client.close()

    return results
#
async def create_resource_utilization_table(
    cpu_results: List[Dict[str, Any]],
    memory_map_str: Dict[str, float],
    memory_total_map: Dict[str, float],
    host_to_display: Dict[str, str],
    instance_to_display: Dict[str, str],
    instance_to_host: Dict[str, str],
) -> List[Dict[str, Any]]:
    """
    Create a resource utilization table showing CPU and memory usage per instance.
    
    Returns a list of dictionaries with:
    - service_name: Display name of the service
    - instance_id: Unique instance identifier
    - instance_name: Display name of the instance
    - cpu_allocation: CPU cores allocated to this instance
    - memory_allocation_gb: Memory allocated in GB to this instance
    - avg_cpu_percent: CPU usage percentage for this instance
    - avg_memory_percent: Memory usage percentage for this instance
    """
    # Convert memory_map back from string keys to tuples
    memory_map = {}
    for key_str, value in memory_map_str.items():
        parts = key_str.split("|")
        host_id = parts[0]
        instance_id = parts[1] if parts[1] != "None" else None
        display_name = parts[2]
        memory_map[(host_id, instance_id, display_name)] = value
    
    # Store per-instance data
    instance_data = []
    
    # Process CPU results
    for cpu_entry in cpu_results:
        host_id = cpu_entry.get("host_id")
        instance_id = cpu_entry.get("instance_id")
        if instance_id == "None":
            instance_id = None
        display_name = cpu_entry.get("display_name", "Unknown")
        cpu_percentage = float(cpu_entry.get("cpu_percentage", 0))
        
        # Find corresponding memory data
        memory_bytes = None
        memory_total_bytes = memory_total_map.get(host_id, 0)
        
        for mem_key, mem_value in memory_map.items():
            if mem_key[0] == host_id and mem_key[1] == instance_id:
                memory_bytes = mem_value
                break
        
        # Calculate metrics from Dynatrace data
        # Memory Total from host (this is the total physical memory on the host)
        memory_total_gb = memory_total_bytes / (1024**3) if memory_total_bytes else 0
        
        # Memory Used - From Host_MemoryUsed_In_Bytes.txt (host-level, in bytes)
        memory_used_bytes_host = memory_bytes if memory_bytes else 0
        memory_used_gb_host = memory_used_bytes_host / (1024**3) if memory_used_bytes_host else 0
        
        # Avg Memory % - Direct calculation from host metrics (not divided by instances)
        # This shows what percentage of the host's total memory is being used
        avg_memory_percent = (memory_used_bytes_host / memory_total_bytes * 100) if memory_total_bytes > 0 and memory_used_bytes_host else 0
        
        # Calculate how many instances are on this host to estimate per-instance allocation
        instances_on_host = [inst for inst, h in instance_to_host.items() if h == host_id]
        num_instances_on_host = len(instances_on_host) if instances_on_host else 1
        
        # Estimate per-instance memory allocation (divide host memory usage among instances)
        memory_used_gb_instance = memory_used_gb_host / num_instances_on_host if memory_used_gb_host > 0 else 0
        
        # Memory allocation - estimate based on per-instance usage + 20% headroom, rounded to 0.5GB
        if memory_used_gb_instance > 0:
            memory_allocation_gb = np.ceil((memory_used_gb_instance * 1.2) * 2) / 2  # Round to 0.5GB
        else:
            memory_allocation_gb = 0.5  # Default minimum allocation
        
        # CPU metrics
        # cpu_percentage is the actual CPU usage from Dynatrace (host-level)
        # Avg CPU % - Shows host-level CPU usage (not divided by instances)
        avg_cpu_percent = cpu_percentage
        
        # Estimate per-instance CPU for allocation calculation
        cpu_percentage_instance = cpu_percentage / num_instances_on_host if num_instances_on_host > 1 else cpu_percentage
        
        # CPU allocation - estimate based on usage with headroom
        # Target 75% utilization: if using 60%, allocation should be ~80%
        if cpu_percentage_instance > 0:
            cpu_cores_allocated = (cpu_percentage_instance / 100.0) / 0.75
        else:
            cpu_cores_allocated = 0.1  # Default minimum allocation
        
        # Get instance display name from mapping
        instance_display_name = instance_to_display.get(instance_id, instance_id) if instance_id else "N/A"
        
        # Get host display name from mapping
        host_display_name = host_to_display.get(host_id, host_id) if host_id else "N/A"
        
        # CPU allocation in millicores (rounded up to nearest 100m for Kubernetes-style)
        cpu_allocation_m = int(np.ceil(cpu_cores_allocated * 10) * 100)
        
        # Skip instances with no instance_id
        if not instance_id:
            continue
            
        instance_row = {
            "service_name": display_name,
            "host_id": host_id or "N/A",
            "instance_id": instance_id,
            "instance_name": instance_display_name,
            "cpu_allocation": f"{cpu_allocation_m}m",
            "memory_allocation_gb": round(memory_allocation_gb, 2),
            "memory_total_gb": round(memory_total_gb, 2),
            "avg_cpu_percent": round(avg_cpu_percent, 1),
            "avg_memory_percent": round(avg_memory_percent, 1)
        }
        
        instance_data.append(instance_row)
    
    # Sort by service name, then instance id
    instance_data.sort(key=lambda x: (x["service_name"], x["instance_id"]))
    
    return instance_data


def format_resource_table_as_text(table_data: List[Dict[str, Any]]) -> str:
    """
    Format the resource utilization table as a tab-separated text table.
    
    Per-instance format:
    Service	Host ID	Instance ID	CPU Allocation	Memory (GB)	Memory Total (GB)	Avg CPU %	Avg Memory %
    """
    lines = []
    
    # Add header
    header = ["Service", "Host ID", "Instance ID", "CPU Allocation", "Memory Total (GB)", "Avg CPU %", "Avg Memory %"]
    lines.append("\t".join(header))
    
    # Add data rows
    for row in table_data:
        service_name = row["service_name"]
        host_id = row.get("host_id", "N/A")
        instance_id = row.get("instance_id", "N/A")
        cpu_alloc = row["cpu_allocation"]
        memory_total_gb = row.get("memory_total_gb", 0)
        avg_cpu_pct = row["avg_cpu_percent"]
        avg_mem_pct = row["avg_memory_percent"]
        
        # Build the line with per-instance data
        parts = [
            service_name,
            str(host_id),
            str(instance_id),
            cpu_alloc,
            f"{memory_total_gb:.2f}",
            f"{avg_cpu_pct:.1f}%",
            f"{avg_mem_pct:.1f}%"
        ]
        
        lines.append("\t".join(parts))
    
    return "\n".join(lines)


async def check_sla_violations_async(
    connection_string      : str,
    container_name         : str,
    sla_blob               : str,
    duration_blob          : str,
    runinfo_blob           : str | None = None,   # ← NEW: auto-derive scale factor
    throughput_scale_factor: float       = 1.0,   # ← fallback if no runinfo_blob
) -> Dict[str, Any]:
    """
    Async blob wrapper — delegates ALL logic to the same parsers + checker
    used in test_local.py:

        parse_runinfo()  →  parse_sla()  →  parse_duration_file()
        →  build_name_mapping()  →  check_sla_violations()

    throughput_scale_factor:
        Auto-derived from runinfo_blob if provided (recommended).
        Falls back to the manually passed value (default 1.0) if runinfo_blob
        is None or the blob cannot be parsed.

    Returns:
    {
        "violations"             : [ ... ],   # all breaching txns (with category)
        "passing"                : [ ... ],   # txns within SLA
        "summary"                : { ... },   # counts by category
        "rt_violations"          : [ ... ],   # rt_breach=True
        "throughput_violations"  : [ ... ],   # throughput_breach=True
        "total_violations"       : int,
        "total_rt_violations"    : int,
        "total_tput_violations"  : int,
        "total_transactions"     : int,
        "throughput_scale_factor": float,     # whichever was used
        "run_id"                 : int | None,
        "steady_state_duration_minutes": float | None,
        "sla_blob"               : str,
        "duration_blob"          : str,
        "runinfo_blob"           : str | None,
    }
    """
    import tempfile
    import os
    from pts_analysis.parsers.parse_runinfo    import parse_runinfo
    from pts_analysis.parsers.parse_sla        import parse_sla
    from pts_analysis.parsers.parse_loadrunner import parse_duration_file
    from pts_analysis.parsers.name_matcher     import build_name_mapping
    from pts_analysis.analyzers.sla_checker    import check_sla_violations

    # ── 1. Download all three blobs ───────────────────────────────────────────
    sla_bytes      = None
    duration_bytes = None
    runinfo_bytes  = None

    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    try:
        container_client = blob_service_client.get_container_client(container_name)

        # RunInfo (optional)
        if runinfo_blob:
            try:
                runinfo_bytes = await (
                    await container_client.get_blob_client(runinfo_blob).download_blob()
                ).readall()
                logger.info("RunInfo blob downloaded: %d bytes  blob=%s",
                            len(runinfo_bytes), runinfo_blob)
            except ResourceNotFoundError:
                logger.warning("RunInfo blob not found: %s — will use throughput_scale_factor=%.4f",
                               runinfo_blob, throughput_scale_factor)

        # SLA
        try:
            sla_bytes = await (
                await container_client.get_blob_client(sla_blob).download_blob()
            ).readall()
            logger.info("SLA blob downloaded: %d bytes  blob=%s", len(sla_bytes), sla_blob)
        except ResourceNotFoundError:
            logger.warning("SLA blob not found: %s", sla_blob)

        # SteadyState duration
        try:
            duration_bytes = await (
                await container_client.get_blob_client(duration_blob).download_blob()
            ).readall()
            logger.info("Duration blob downloaded: %d bytes  blob=%s", len(duration_bytes), duration_blob)
        except ResourceNotFoundError:
            logger.warning("Duration blob not found: %s", duration_blob)

    except Exception as e:
        logger.error("Blob download error: %s", e)
    finally:
        await blob_service_client.close()

    # ── 2. Guard: mandatory blobs missing ─────────────────────────────────────
    if not sla_bytes or not duration_bytes:
        missing = []
        if not sla_bytes:      missing.append(sla_blob)
        if not duration_bytes: missing.append(duration_blob)
        logger.error("Cannot run SLA check — missing blobs: %s", missing)
        return {
            "violations"                   : [],
            "passing"                      : [],
            "rt_violations"                : [],
            "throughput_violations"        : [],
            "summary"                      : {},
            "total_violations"             : 0,
            "total_rt_violations"          : 0,
            "total_tput_violations"        : 0,
            "total_transactions"           : 0,
            "throughput_scale_factor"      : throughput_scale_factor,
            "run_id"                       : None,
            "steady_state_duration_minutes": None,
            "sla_blob"                     : sla_blob,
            "duration_blob"                : duration_blob,
            "runinfo_blob"                 : runinfo_blob,
            "error"                        : f"Missing blobs: {missing}",
        }

    # ── 3. Write to temp files → parse ────────────────────────────────────────
    sla_tmp      = None
    duration_tmp = None
    runinfo_tmp  = None
    runinfo_data = None

    try:
        # RunInfo temp file (.txt)
        if runinfo_bytes:
            with tempfile.NamedTemporaryFile(suffix=".txt", delete=False, mode="wb") as f:
                f.write(runinfo_bytes)
                runinfo_tmp = f.name
            try:
                runinfo_data = parse_runinfo(runinfo_tmp)
                # override the passed-in scale factor with the derived value
                throughput_scale_factor = runinfo_data["throughput_scale_factor"]
                logger.info(
                    "RunInfo parsed: run_id=%s  ss_duration=%.2f min  scale_factor=%.4f",
                    runinfo_data["run_id"],
                    runinfo_data["steady_state_duration_minutes"],
                    throughput_scale_factor,
                )
            except Exception as e:
                logger.warning("Failed to parse RunInfo blob — falling back to scale_factor=%.4f: %s",
                               throughput_scale_factor, e)

        # SLA temp file (.xlsx)
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as f:
            f.write(sla_bytes)
            sla_tmp = f.name

        # Duration temp file (.xlsx)
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as f:
            f.write(duration_bytes)
            duration_tmp = f.name

        # ── exact same call chain as test_local.py Steps 2, 3, 4, 5 ──────────
        sla      = parse_sla(sla_tmp, throughput_scale_factor=throughput_scale_factor)
        steady   = parse_duration_file(duration_tmp)
        name_map = build_name_mapping(
            sla_names    = list(sla["transactions"].keys()),
            steady_names = list(steady["transactions"].keys()),
        )
        result = check_sla_violations(sla, steady, name_map)

    finally:
        for tmp in (runinfo_tmp, sla_tmp, duration_tmp):
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)

    # ── 4. Enrich result with backward-compat splits + metadata ───────────────
    all_violations  = result["violations"]   # already sorted by severity
    rt_violations   = [v for v in all_violations if v["rt_breach"]]
    tput_violations = [v for v in all_violations if v["throughput_breach"]]

    logger.info(
        "check_sla_violations_async done: total=%d  rt=%d  tput=%d  passing=%d",
        len(all_violations), len(rt_violations), len(tput_violations),
        len(result.get("passing", [])),
    )

    return {
        **result,                                    # violations, passing, summary
        "rt_violations"                : rt_violations,
        "throughput_violations"        : tput_violations,
        "total_violations"             : len(all_violations),
        "total_rt_violations"          : len(rt_violations),
        "total_tput_violations"        : len(tput_violations),
        "total_transactions"           : result["summary"].get("total_checked", 0),
        "throughput_scale_factor"      : throughput_scale_factor,
        "run_id"                       : runinfo_data["run_id"] if runinfo_data else None,
        "steady_state_duration_minutes": runinfo_data["steady_state_duration_minutes"] if runinfo_data else None,
        "sla_blob"                     : sla_blob,
        "duration_blob"                : duration_blob,
        "runinfo_blob"                 : runinfo_blob,
    }


async def read_trace_ids_from_blob(
    connection_string: str,
    container_name: str,
    blob_name: str,
) -> List[str]:
    """
    Reads trace_summary.csv from Azure Blob Storage and returns trace.id values
    where http_error_span_count > 0 OR http_client_error_count > 0.
    """
    import csv as csv_module

    trace_ids = []
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)

    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(blob_name)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("trace_summary.csv blob not found: %s", blob_name)
            return trace_ids

        content = (await downloader.readall()).decode("utf-8")
        reader = csv_module.DictReader(io.StringIO(content))
        fieldnames = reader.fieldnames or []

        if 'trace.id' not in fieldnames:
            logger.warning("Column 'trace.id' not found in %s. Available columns: %s", blob_name, fieldnames)
            return trace_ids

        has_error_span_col = 'http_error_span_count' in fieldnames
        has_client_error_col = 'http_client_error_count' in fieldnames

        for row in reader:
            trace_id = row.get('trace.id')
            if not trace_id:
                continue
            try:
                error_span_count = float(row.get('http_error_span_count', 0) or 0) if has_error_span_col else 0
                client_error_count = float(row.get('http_client_error_count', 0) or 0) if has_client_error_col else 0
            except (ValueError, TypeError):
                continue

            if error_span_count > 0 or client_error_count > 0:
                trace_ids.append(trace_id)

        logger.info("Read %d error trace IDs from blob %s", len(trace_ids), blob_name)

    except Exception as e:
        logger.error("Error reading trace IDs from blob %s: %s", blob_name, e)
    finally:
        await blob_service_client.close()

    return trace_ids



async def extract_top_exclusive_span_rows_async(
    connection_string: str,
    container_name: str,
    trace_calls_blob: str,
    trace_ids: List[str],
) -> Dict[str, Dict[str, str]]:
    """
    For each trace id in `trace_ids`, find the row in trace_calls.csv (from the blob)
    that has the highest `exclusive_s` value and return a mapping:
      trace_id -> csv row dict (as returned by csv.DictReader)

    If a trace id has no matching rows in the CSV it will be absent from the result.
    """
    import csv as csv_module

    result: Dict[str, Dict[str, str]] = {}
    top_values: Dict[str, float] = {}

    trace_ids_set = set(trace_ids)

    blob_service_client = BlobServiceClient.from_connection_string(connection_string)

    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(trace_calls_blob)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("trace_calls.csv blob not found: %s", trace_calls_blob)
            return result

        content = (await downloader.readall()).decode("utf-8")
        reader = csv_module.DictReader(io.StringIO(content))
        fieldnames = reader.fieldnames or []

        if 'trace.id' not in fieldnames:
            logger.warning("Column 'trace.id' not found in %s. Available columns: %s", trace_calls_blob, fieldnames)
            return result

        # Try to find a column that represents exclusive seconds
        exclusive_col = None
        for candidate in ('exclusive_s', 'exclusiveSeconds', 'exclusive_sec', 'exclusive'):
            if candidate in fieldnames:
                exclusive_col = candidate
                break

        if exclusive_col is None:
            # fallback: try any column that contains 'exclusive' (case-insensitive)
            for fn in fieldnames:
                if 'exclusive' in fn.lower():
                    exclusive_col = fn
                    break

        if exclusive_col is None:
            logger.warning("No exclusive column found in %s. Available columns: %s", trace_calls_blob, fieldnames)
            return result

        for row in reader:
            tid = row.get('trace.id')
            if not tid or tid not in trace_ids_set:
                continue

            raw_val = row.get(exclusive_col, "") or ""
            try:
                val = float(raw_val)
            except (ValueError, TypeError):
                # If cannot parse, treat as 0
                val = 0.0

            prev = top_values.get(tid)
            if prev is None or val > prev:
                top_values[tid] = val
                result[tid] = row

        logger.info("Extracted top exclusive rows for %d traces from %s", len(result), trace_calls_blob)

    except Exception as e:
        logger.error("Error extracting top exclusive rows from %s: %s", trace_calls_blob, e)
    finally:
        await blob_service_client.close()

    return result

async def read_trace_ids_with_sla_async(
    connection_string: str,
    container_name: str,
    trace_calls_blob: str,
    sla_blob: str,
    trace_ids: List[str] | None = None,
    match_strategy: str = "exact_then_endswith",
) -> Dict[str, float]:
    """
    Return a mapping of trace.id -> Response time SLA (milliseconds) for trace rows
    in trace_calls.csv that can be matched to an SLA entry.

    Behavior:
    - If `trace_ids` is provided, uses extract_top_exclusive_span_rows_async to pick the
      representative row per trace and matches that row's method/path against SLA.
    - If `trace_ids` is None, scans trace_calls.csv and picks the first matched SLA
      per trace.id (first win).
    - Matching: exact path normalized, then endswith longest-match fallback (configurable).
    - Returns only trace ids that had a matched SLA value (float milliseconds).
    """
    import csv as csv_module
    from urllib.parse import unquote
    from typing import Optional

    def normalize_url(u: str) -> str:
        if not u:
            return u
        u = u.strip()
        u = re.split(r"[?#]", u)[0]
        if not u.startswith("/"):
            parts = re.split(r"https?://", u, maxsplit=1)
            if len(parts) == 2 and "/" in parts[1]:
                u = "/" + parts[1].split("/", 1)[1]
            else:
                u = "/" + u
        if u != "/" and u.endswith("/"):
            u = u[:-1]
        try:
            u = unquote(u)
        except Exception:
            pass
        return u

    def parse_sla_value(val: Any) -> Optional[float]:
        """
        Extract numeric portion of SLA cell and return value in seconds.
        Heuristics:
         - "200ms" -> 0.2
         - "5 s" or "5 seconds" -> 5.0
         - no unit: assume milliseconds if numeric > 10 (-> convert to seconds), otherwise seconds.
        Returns None if cannot parse.
        """
        if val is None:
            return None
        s = str(val).strip()
        if not s:
            return None
        s_lower = s.lower()
        # find first numeric token
        m = re.search(r"([0-9]*\.?[0-9]+)", s)
        if not m:
            return None
        try:
            num = float(m.group(1))
        except Exception:
            return None

        # explicit ms -> convert to seconds
        if "ms" in s_lower:
            return num / 1000.0
        # explicit seconds -> return as seconds
        if any(tok in s_lower for tok in ("s", "sec", "second")):
            return num
        # no explicit unit -> heuristic: treat >10 as ms (common), else seconds
        try:
            if num > 10:
                logger.debug("parse_sla_value: no unit found, assuming ms for '%s' -> %.3fs", s, num/1000.0)
                return num / 1000.0
            else:
                logger.debug("parse_sla_value: no unit found, assuming seconds for '%s' -> %.3fs", s, num)
                return num
        except Exception:
            return num

    result: Dict[str, float] = {}
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)

    try:
        sla_client = blob_service_client.get_container_client(container_name).get_blob_client(sla_blob)
        try:
            sla_down = await sla_client.download_blob()
            sla_bytes = await sla_down.readall()
        except ResourceNotFoundError:
            logger.warning("SLA blob not found: %s", sla_blob)
            sla_bytes = b""
        except Exception as e:
            logger.error("Error downloading SLA blob %s: %s", sla_blob, e)
            sla_bytes = b""

        sla_rows = []
        if sla_bytes:
            # Support XLS/XLSX (preferred) and CSV fallback
            lower = (sla_blob or "").lower()
            try:
                if lower.endswith((".xlsx", ".xls")):
                    try:
                        import pandas as pd  # optional dependency; faster & robust
                        df = pd.read_excel(io.BytesIO(sla_bytes))
                        df = df.fillna("")  # normalize NaNs
                        sla_rows = df.to_dict(orient="records")
                    except Exception:
                        # fallback to openpyxl if pandas not available
                        try:
                            from openpyxl import load_workbook
                            wb = load_workbook(io.BytesIO(sla_bytes), read_only=True, data_only=True)
                            ws = wb.active
                            rows = list(ws.iter_rows(values_only=True))
                            if rows:
                                headers = [str(h).strip() if h is not None else "" for h in rows[0]]
                                for r in rows[1:]:
                                    rowdict = {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
                                    sla_rows.append(rowdict)
                        except Exception as e:
                            logger.error("Failed to parse SLA XLSX blob: %s", e)
                            sla_rows = []
                else:
                    # assume text CSV
                    try:
                        text = sla_bytes.decode("utf-8")
                    except Exception:
                        try:
                            text = sla_bytes.decode("latin-1")
                        except Exception:
                            text = ""
                    if text:
                        sla_rows = list(csv_module.DictReader(io.StringIO(text)))
            except Exception as e:
                logger.error("Error parsing SLA blob %s: %s", sla_blob, e)
                sla_rows = []
        # discover SLA columns
        sla_url_col = None
        sla_time_col = None
        if sla_rows:
            cols = list(sla_rows[0].keys())
            # candidate name checks (case-insensitive)
            url_name_candidates = ("url", "urls", "endpoint", "path", "url(s)", "urls(s)")
            # prefer exact 95th percentile labels and common variants
            time_name_candidates = (
                "response time sla (95th percentile)",
                "response time sla (95th)",
                "response time (95th percentile)",
                "response time sla",
                "response_time_sla",
                "response time (sla)",
                "95th percentile",
                "95th",
                "sla",
            )
            for c in cols:
                if not c:
                    continue
                cl = c.lower().strip()
                if any(cl == cand for cand in url_name_candidates):
                    sla_url_col = c
                # prefer exact 95th variants first by checking startswith/contains with high priority
                if any(cl == cand for cand in time_name_candidates[:3]):
                    sla_time_col = c
                    break
            # if not found above, try broader matches
            if sla_time_col is None:
                for c in cols:
                    if not c:
                        continue
                    cl = c.lower().strip()
                    if any(k in cl for k in ("response time", "response_time", "response", "sla", "95th")):
                        sla_time_col = c
                        break
            if sla_url_col is None:
                for c in cols:
                    if not c:
                        continue
                    cl = c.lower().strip()
                    if any(k in cl for k in ("url", "path", "endpoint")):
                        sla_url_col = c
                        break
            # last-resort fallbacks
            if sla_url_col is None and cols:
                sla_url_col = cols[0]
            if sla_time_col is None and len(cols) > 1:
                for c in cols:
                    if c != sla_url_col:
                        sla_time_col = c
                        break
            logger.info("SLA columns detected: url_col=%s time_col=%s", sla_url_col, sla_time_col)

        # build index
        exact_map: Dict[str, Dict[str, Any]] = {}
        sla_candidates: List[Dict[str, Any]] = []
        for r in sla_rows:
            raw_url = (r.get(sla_url_col) or "") if sla_url_col else ""
            norm = normalize_url(raw_url)
            sla_ms = parse_sla_value((r.get(sla_time_col) or "") if sla_time_col else "")
            entry = {"raw_url": raw_url, "norm_url": norm, "sla_ms": sla_ms, "row": r}
            if norm:
                exact_map[norm] = entry
            sla_candidates.append(entry)

        # Helper to match a path -> sla_ms
        def match_path_to_sla(path: str) -> Optional[float]:
            if not path:
                return None
            norm_path = normalize_url(path)
            # exact
            if match_strategy in ("exact_then_endswith", "exact_only") and norm_path in exact_map:
                return exact_map[norm_path].get("sla_ms")
            # endswith fallback
            if match_strategy in ("exact_then_endswith", "endswith_only"):
                best = None
                best_len = -1
                for cand in sla_candidates:
                    cand_norm = cand.get("norm_url") or ""
                    if not cand_norm:
                        continue
                    if cand_norm.endswith(norm_path) or norm_path.endswith(cand_norm):
                        l = len(cand_norm)
                        if l > best_len:
                            best = cand
                            best_len = l
                if best:
                    return best.get("sla_ms")
            return None

        # If trace_ids provided, use top exclusive rows for each trace
        trace_rows_map: Dict[str, Dict[str, str]] = {}
        if trace_ids:
            top_rows = await extract_top_exclusive_span_rows_async(
                connection_string, container_name, trace_calls_blob, trace_ids
            )
            # top_rows maps trace_id -> row dict
            trace_rows_map = top_rows
        else:
            # scan trace_calls.csv and collect first-match per trace.id
            tc_client = blob_service_client.get_container_client(container_name).get_blob_client(trace_calls_blob)
            try:
                tc_down = await tc_client.download_blob()
            except ResourceNotFoundError:
                logger.warning("trace_calls.csv blob not found: %s", trace_calls_blob)
                return result
            content = (await tc_down.readall()).decode("utf-8")
            reader = csv_module.DictReader(io.StringIO(content))
            for row in reader:
                tid = row.get("trace.id")
                if not tid:
                    continue
                if tid in result:
                    continue  # already matched
                raw_method = (row.get("method") or "").strip()
                path = ""
                m = re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b\s+(/[^ \|\t]*)", raw_method, re.IGNORECASE)
                if m:
                    path = m.group(1)
                else:
                    m2 = re.search(r"(/[^ \|\t]*)", raw_method)
                    if m2:
                        path = m2.group(1)
                    else:
                        m3 = re.search(r"https?://[^/]+(/[^ \|\t]*)", raw_method)
                        if m3:
                            path = m3.group(1)
                sla_ms = match_path_to_sla(path)
                if sla_ms is not None:
                    result[tid] = sla_ms
            # done scanning
            logger.info("read_trace_ids_with_sla_async: scanned trace_calls, matched=%d sla_rows=%d", len(result), len(sla_rows))
            return result

        # If we have top rows, match each
        for tid, row in trace_rows_map.items():
            raw_method = (row.get("method") or "").strip()
            path = ""
            m = re.search(r"\b(?:GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b\s+(/[^ \|\t]*)", raw_method, re.IGNORECASE)
            if m:
                path = m.group(1)
            else:
                m2 = re.search(r"(/[^ \|\t]*)", raw_method)
                if m2:
                    path = m2.group(1)
                else:
                    m3 = re.search(r"https?://[^/]+(/[^ \|\t]*)", raw_method)
                    if m3:
                        path = m3.group(1)
            sla_ms = match_path_to_sla(path)
            if sla_ms is not None:
                result[tid] = sla_ms

        logger.info("read_trace_ids_with_sla_async: matched=%d for requested trace_ids=%d", len(result), len(trace_rows_map))

    except Exception as e:
        logger.error("Error in read_trace_ids_with_sla_async: %s", e)
    finally:
        await blob_service_client.close()

    return result


async def filter_traces_exceeding_sla_async(
    connection_string: str,
    container_name: str,
    trace_calls_blob: str,
    sla_map: Dict[str, float],
) -> List[Dict[str, Any]]:
    """
    For every unique trace.id in trace_calls.csv determine the largest `exclusive`
    value (prefer column named "exclusive_s"). Compare that per-trace maximum
    to the SLA value in `sla_map` (numeric). Return a list of dicts:
      [{ "trace_id": <id>, "exclusive_s": <value> }, ...]

    Notes:
      - Assumes sla_map contains numeric SLA values (parsed numeric portion).
      - If multiple rows exist for a trace.id the maximum exclusive value is used.
      - Returns an empty list if no exclusive column or no matches.
    """
    import csv as csv_module

    best_values: Dict[str, float] = {}
    results: List[Dict[str, Any]] = []

    blob_service_client = BlobServiceClient.from_connection_string(connection_string)

    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(trace_calls_blob)

        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("trace_calls.csv blob not found: %s", trace_calls_blob)
            return []

        content = (await downloader.readall()).decode("utf-8")
        reader = csv_module.DictReader(io.StringIO(content))
        fieldnames = reader.fieldnames or []

        if 'trace.id' not in fieldnames:
            logger.warning("Column 'trace.id' not found in %s. Available columns: %s", trace_calls_blob, fieldnames)
            return []

        # Prefer explicit "exclusive_s" column if present, otherwise use heuristics
        exclusive_col = None
        if "exclusive_s" in fieldnames:
            exclusive_col = "exclusive_s"
        else:
            for candidate in ('exclusive_s', 'exclusiveSeconds', 'exclusive_sec', 'exclusive'):
                if candidate in fieldnames:
                    exclusive_col = candidate
                    break
            if exclusive_col is None:
                for fn in fieldnames:
                    if 'exclusive' in fn.lower():
                        exclusive_col = fn
                        break

        if exclusive_col is None:
            logger.warning("No exclusive column found in %s. Available columns: %s", trace_calls_blob, fieldnames)
            return []

        # First pass: compute max exclusive value per trace.id
        for row in reader:
            tid = row.get('trace.id')
            if not tid:
                continue
            raw_val = (row.get(exclusive_col) or "").strip()
            try:
                exclusive_val = float(raw_val)
            except (ValueError, TypeError):
                # skip unparseable values
                continue

            prev = best_values.get(tid)
            if prev is None or exclusive_val > prev:
                best_values[tid] = exclusive_val

        if not best_values:
            logger.info("No parsable exclusive values found in %s", trace_calls_blob)
            return []

        # Compare per-trace max exclusive value to SLA and collect exceeders
        for tid, max_exclusive in best_values.items():
            if tid not in sla_map:
                continue
            sla_val = sla_map.get(tid)
            if sla_val is None:
                continue
            try:
                if max_exclusive > float(sla_val):
                    results.append({"trace_id": tid, "exclusive_s": max_exclusive})
            except Exception:
                continue

        logger.info(
            "filter_traces_exceeding_sla_async: traces_exceeded=%d of sla_map=%d (exclusive_col=%s)",
            len(results),
            len(sla_map),
            exclusive_col,
        )

    except Exception as e:
        logger.error("Error filtering traces exceeding SLA from %s: %s", trace_calls_blob, e)
    finally:
        await blob_service_client.close()

    return results

# ---------- High-level session summarizer ----------
async def summarize_dynatrace_files_async(
    connection_string: str,
    container_name: str,
    session_prefix: str,
    file_list: List[str],
) -> Dict[str, Any]:
    """
    High-level Dynatrace analysis for a session.
    """
    logger.info("summarize_dynatrace_files_async: expected files=%s", file_list)

    mapping_blob = f"{session_prefix}Service_ID_to_Service_Name_Mapping.txt"
    cpu_blob = f"{session_prefix}Host_CPUUsed_In_Percentage.txt"
    memory_blob = f"{session_prefix}Host_MemoryUsed_In_Bytes.txt"
    memory_total_blob = f"{session_prefix}Host_MemoryTotal_In_Bytes.txt"
    hostname_blob = f"{session_prefix}HostName_to_ServerName_Mapping.txt"
    response_blob = f"{session_prefix}Services_Response_Times_In_Microseconds.txt"

    # Build mappings from Service_ID_to_Service_Name_Mapping.txt (like local version)
    host_to_display, instance_to_host, instance_to_display = await build_mappings_async(
        connection_string, container_name, mapping_blob
    )
    logger.info("Built Dynatrace mappings: hosts=%d, instances=%d, host-instance=%d",
                len(host_to_display), len(instance_to_display), len(instance_to_host))

    # Parse other JSON blobs
    host_id_to_server = await parse_host_name_mapping_async(
        connection_string, container_name, hostname_blob
    )
    logger.info("Parsed host name mapping: hosts=%d", len(host_id_to_server))

    service_response = await parse_service_response_times_async(
        connection_string, container_name, response_blob
    )
    logger.info("Parsed service response times: services=%d", len(service_response))
    
    memory_total_map = await extract_memory_total_async(
        connection_string, container_name, memory_total_blob
    )
    logger.info("Parsed memory total: hosts=%d", len(memory_total_map))
    
    memory_map = await extract_memory_usage_async(
        connection_string,
        container_name,
        memory_blob,
        host_to_display,
        instance_to_host,
        instance_to_display,
    )
    logger.info("Parsed memory usage: entries=%d", len(memory_map))
    
    cpu_results = await extract_cpu_usage_async(
        connection_string,
        container_name,
        cpu_blob,
        host_to_display,
        instance_to_host,
        instance_to_display,
    )
    logger.info("Parsed CPU usage: entries=%d", len(cpu_results))

    # Don't filter if we have no mappings - keep the data with "Unknown"
    if host_to_display or instance_to_host or instance_to_display:
        # Filter out entries with None instance_id and "Unknown" display name
        cpu_results_filtered = [
            (host_id, inst_id, display, cpu_val)
            for host_id, inst_id, display, cpu_val in cpu_results
            if not (inst_id is None and display == "Unknown")
        ]
        
        memory_map_filtered = {
            k: v for k, v in memory_map.items()
            if not (k[1] is None and k[2] == "Unknown")
        }
    else:
        # No mappings found, keep all data
        logger.warning("No host mappings found, keeping all data including 'Unknown' entries")
        cpu_results_filtered = cpu_results
        memory_map_filtered = memory_map
    
    # Convert tuple keys to strings for JSON serialization
    memory_map_serializable = {
        f"{k[0]}|{k[1] if k[1] else 'None'}|{k[2]}": v 
        for k, v in memory_map_filtered.items()
    }

    # Also convert cpu_results to serializable format
    cpu_results_serializable = [
        {
            "host_id": host_id,
            "instance_id": inst_id if inst_id else "None",
            "display_name": display,
            "cpu_percentage": cpu_val
        }
        for host_id, inst_id, display, cpu_val in cpu_results_filtered
    ]

    # Generate resource utilization table
    table_data = await create_resource_utilization_table(
        cpu_results_serializable,
        memory_map_serializable,
        memory_total_map,
        host_to_display,
        instance_to_display,
        instance_to_host,
    )
    
    text_format = format_resource_table_as_text(table_data)
    
    # Calculate summary statistics (per-instance data)
    total_instances = len(table_data)
    total_cpu_allocated = sum(
        float(row["cpu_allocation"].replace("m", "")) / 1000 
        for row in table_data
    ) if table_data else 0
    total_memory_allocated_gb = sum(row["memory_allocation_gb"] for row in table_data) if table_data else 0
    avg_cpu_utilization = np.mean([row["avg_cpu_percent"] for row in table_data]) if table_data else 0
    avg_memory_utilization = np.mean([row["avg_memory_percent"] for row in table_data]) if table_data else 0
    
    summary_stats = {
        "total_instances": total_instances,
        "total_cpu_cores_allocated": round(total_cpu_allocated, 2),
        "total_memory_gb_allocated": round(total_memory_allocated_gb, 2),
        "avg_cpu_utilization_percent": round(avg_cpu_utilization, 1),
        "avg_memory_utilization_percent": round(avg_memory_utilization, 1)
    }
    
    resource_report = {
        "table_data": table_data,
        "text_format": text_format,
        "summary_stats": summary_stats
    }

    logger.info("Generated resource utilization report: services=%d, text_format_lines=%d",
                len(table_data),
                len(text_format.splitlines()))

    summary: Dict[str, Any] = {
        "resource_utilization_report": resource_report,
    }

    # Read trace IDs with errors from trace_summary.csv
    trace_blob = f"{session_prefix}trace_summary.csv"
    error_trace_ids = await read_trace_ids_from_blob(
        connection_string, container_name, trace_blob
    )
    logger.info("Found %d trace IDs with errors", len(error_trace_ids))
    
    summary["error_traces"] = {
        "trace_ids": error_trace_ids,
        "total_error_traces": len(error_trace_ids),
    }

    # Expose simple keys for downstream consumers (report generator expects these)
    summary["trace_ids"] = error_trace_ids
    summary["error_trace_ids"] = error_trace_ids

    trace_calls_blob = f"{session_prefix}trace_calls.csv"
    sla_blob = f"{session_prefix.rstrip('/')}/sla/SLA_Limits.xlsx"
    try:
        sample_files = file_list[:10] if isinstance(file_list, list) else []
        logger.info(
            "Dynatrace blob resolution: session_prefix='%s' (rstripped='%s') file_list_count=%d file_list_sample=%s",
            session_prefix,
            session_prefix.rstrip('/'),
            len(file_list) if isinstance(file_list, list) else 0,
            sample_files,
        )
        logger.info("Resolved blobs: trace_calls_blob='%s' sla_blob='%s'", trace_calls_blob, sla_blob)
    except Exception:
        logger.debug("Failed to log blob resolution info", exc_info=True)

    sla_map = await read_trace_ids_with_sla_async(
            connection_string,
            container_name,
            trace_calls_blob,
            sla_blob,
            trace_ids=None,
            match_strategy="exact_then_endswith",
        )

        # Log SLA map details for debugging (size and sample)
    try:
            logger.info("SLA map size=%d", len(sla_map))
            if sla_map:
                sample_items = list(sla_map.items())[:5]
                logger.info("SLA sample (up to 5): %s", sample_items)
            else:
                logger.info("SLA map is empty; verify SLA blob contents and detected columns")
    except Exception:
            logger.debug("Failed to log SLA map sample", exc_info=True)

    exceeded = await filter_traces_exceeding_sla_async(
            connection_string,
            container_name,
            trace_calls_blob,
            sla_map,
        )

        # normalize exceeded -> list of detail dicts and list of ids
    if isinstance(exceeded, dict):
        exceeded_details = [{"trace_id": k, "exclusive_s": v} for k, v in exceeded.items()]
    else:
        exceeded_details = exceeded
        exceeded_ids = [d.get("trace_id") for d in exceeded_details]

        # DEBUG: log exceeder results and context to help trace missing entries
    try:
        logger.info("Traces exceeding SLA: count=%d sla_map_size=%d", len(exceeded_ids), len(sla_map))
        if exceeded_details:
            logger.info("Sample traces_exceeding_sla (up to 10): %s", exceeded_details[:10])
        else:
            logger.info("No traces exceeded SLA. Check: trace_calls blob exists, exclusive column parsed, SLA rows matched.")
    except Exception:
        logger.debug("Failed to log traces exceeding SLA sample", exc_info=True)

    summary["traces_exceeding_sla"] = {
            "trace_ids": exceeded_ids,
            "details": exceeded_details,
            "total": len(exceeded_ids),
            "sla_map_size": len(sla_map),
            "sla_blob": sla_blob,
            "trace_calls_blob": trace_calls_blob,
        }
    logger.info("Found %d traces exceeding SLA (sla_rows=%d)", len(exceeded_ids), len(sla_map))


    logger.info("summarize_dynatrace_files_async: completed for session_prefix=%s", session_prefix)
    logger.info("Dynatrace summary (filtered): cpu_results=%d, memory_map=%d", 
                len(cpu_results_filtered), len(memory_map_filtered))
    return summary


def _pick_blob_by_suffix(blob_names: List[str], suffixes: List[str]) -> str | None:
    """Pick the first blob whose name ends with one of the suffixes (case-insensitive)."""
    if not blob_names:
        return None
    lowered = [(b, b.lower()) for b in blob_names]
    for suffix in suffixes:
        sfx = suffix.lower()
        for original, candidate in lowered:
            if candidate.endswith(sfx):
                return original
    return None


async def _list_blobs_for_prefixes(
    connection_string: str,
    container_name: str,
    prefixes: List[str],
) -> List[str]:
    """List all blobs under the given prefixes."""
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    found: List[str] = []
    try:
        container_client = blob_service_client.get_container_client(container_name)
        for prefix in prefixes:
            async for blob in container_client.list_blobs(name_starts_with=prefix):
                found.append(blob.name)
    finally:
        await blob_service_client.close()
    return found


async def _download_blob_to_temp_file(
    connection_string: str,
    container_name: str,
    blob_name: str,
    suffix: str,
) -> str | None:
    """Download a blob to a temp file and return the file path."""
    blob_service_client = BlobServiceClient.from_connection_string(connection_string)
    try:
        container_client = blob_service_client.get_container_client(container_name)
        blob_client = container_client.get_blob_client(blob_name)
        try:
            downloader = await blob_client.download_blob()
        except ResourceNotFoundError:
            logger.warning("Blob not found: %s", blob_name)
            return None

        payload = await downloader.readall()
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False, mode="wb") as tmp:
            tmp.write(payload)
            return tmp.name
    finally:
        await blob_service_client.close()


async def analyze_sla_rca_from_blob_async(
    connection_string: str,
    container_name: str,
    session_id: str,
) -> Dict[str, Any]:
    """
    Run the local SLA/RCA analysis pipeline using session blobs in deployed env.

    Returns keys intended for workflow state `analysis_result`:
      - sla_check
      - degradation
      - trace_matches
      - util_analysis
      - rca
      - common_causes
      - key_obs
    """
    runinfo_tmp = None
    sla_tmp = None
    steady_tmp = None
    avg_tmp = None
    trace_summary_tmp = None
    trace_calls_tmp = None
    combined_spans_tmp = None
    resource_util_tmp = None
    service_problems_tmp = None

    try:
        # Lazy imports keep startup lightweight and isolate migration scope.
        from pts_analysis.parsers.parse_runinfo import parse_runinfo
        from pts_analysis.parsers.parse_sla import parse_sla
        from pts_analysis.parsers.parse_loadrunner import parse_duration_file
        from pts_analysis.parsers.name_matcher import build_name_mapping
        from pts_analysis.parsers.parse_avg_response_time import parse_avg_response_time
        from pts_analysis.analyzers.degradation_analyzer import find_degradation_windows
        from pts_analysis.parsers.parse_traces import parse_trace_summary, parse_trace_calls
        from pts_analysis.parsers.parse_combined_spans import parse_combined_spans
        from pts_analysis.analyzers.sla_checker import check_sla_violations
        from pts_analysis.analyzers.trace_matcher import match_transactions_to_traces
        from pts_analysis.parsers.parse_utilization import parse_resource_utilization, parse_service_problems
        from pts_analysis.analyzers.service_utilization_analyzer import analyze_service_utilization
        from pts_analysis.analyzers.root_cause import assemble_root_cause, assemble_common_causes
        from pts_analysis.analyzers.key_observations import assemble_key_observations

        base = f"pts/{session_id}"
        all_blobs = await _list_blobs_for_prefixes(
            connection_string,
            container_name,
            [f"{base}/loadrunner/", f"{base}/dynatrace/", f"{base}/sla/"],
        )

        if not all_blobs:
            return {
                "status": "failed",
                "error": "No blobs found for session",
                "session_id": session_id,
            }

        resolved = {
            "runinfo": _pick_blob_by_suffix(all_blobs, ["/RunInfo.txt"]),
            # Prefer dedicated SLA folder/file naming to avoid selecting unrelated xlsx files.
            "sla": _pick_blob_by_suffix(
                all_blobs,
                [
                    "/sla/VVE_SLAs_052026_ReFormatted_v2.xlsx",
                    "/sla/VVE_SLAs_052026_ReFormatted.xlsx",
                    "/sla/SLA_Limits.xlsx",
                    "/sla/",
                ],
            ),
            "steady": _pick_blob_by_suffix(all_blobs, ["/SteadyStateDuration.xlsx", "/SteadyStateSummary.xlsx"]),
            "avg_rt": _pick_blob_by_suffix(all_blobs, ["/Raw Data - Average Transaction Response Time.csv", "/AverageTransactionResponseTime.csv"]),
            "trace_summary": _pick_blob_by_suffix(all_blobs, ["/trace_summary.csv"]),
            "trace_calls": _pick_blob_by_suffix(all_blobs, ["/trace_calls.csv"]),
            "combined_spans": _pick_blob_by_suffix(all_blobs, ["/combined_spans.csv"]),
            "resource_util": _pick_blob_by_suffix(all_blobs, ["/ServicesUtilization/ResourceUtilization.json", "/ResourceUtilization.json"]),
            "service_problems": _pick_blob_by_suffix(all_blobs, ["/ServicesUtilization/service_problems.json", "/service_problems.json"]),
        }

        # Fallback if the suffix-based SLA lookup only found folder marker style.
        if resolved.get("sla") and resolved["sla"].lower().endswith("/sla/"):
            sla_candidates = [
                b for b in all_blobs
                if b.lower().startswith(f"{base}/sla/") and b.lower().endswith(".xlsx")
            ]
            resolved["sla"] = sla_candidates[0] if sla_candidates else None

        required = ["sla", "steady", "trace_summary", "trace_calls", "combined_spans"]
        missing_required = [k for k in required if not resolved.get(k)]
        if missing_required:
            return {
                "status": "failed",
                "error": f"Missing required blobs: {missing_required}",
                "resolved_blobs": resolved,
                "session_id": session_id,
            }

        # Download to temp files (parser-compatible path-based APIs).
        if resolved["runinfo"]:
            runinfo_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["runinfo"], ".txt")
        if resolved["sla"]:
            sla_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["sla"], ".xlsx")
        if resolved["steady"]:
            steady_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["steady"], ".xlsx")
        if resolved["avg_rt"]:
            avg_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["avg_rt"], ".csv")
        if resolved["trace_summary"]:
            trace_summary_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["trace_summary"], ".csv")
        if resolved["trace_calls"]:
            trace_calls_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["trace_calls"], ".csv")
        if resolved["combined_spans"]:
            combined_spans_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["combined_spans"], ".csv")
        if resolved["resource_util"]:
            resource_util_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["resource_util"], ".json")
        if resolved["service_problems"]:
            service_problems_tmp = await _download_blob_to_temp_file(connection_string, container_name, resolved["service_problems"], ".json")

        runinfo = parse_runinfo(runinfo_tmp) if runinfo_tmp else {
            "run_id": None,
            "throughput_scale_factor": 1.0,
            "steady_state_duration_minutes": None,
            "steady_state_start_time": None,
            "steady_state_end_time": None,
            "test_start_time": None,
        }

        sla = parse_sla(sla_tmp, throughput_scale_factor=runinfo.get("throughput_scale_factor", 1.0))
        steady = parse_duration_file(steady_tmp)
        name_map = build_name_mapping(
            sla_names=list(sla.get("transactions", {}).keys()),
            steady_names=list(steady.get("transactions", {}).keys()),
        )

        violations = check_sla_violations(sla, steady, name_map)
        violations["run_id"] = runinfo.get("run_id")
        violations["steady_state_duration_minutes"] = runinfo.get("steady_state_duration_minutes")
        violations["throughput_scale_factor"] = runinfo.get("throughput_scale_factor", 1.0)

        degradation = {"transactions": {}, "summary": {"total_transactions_analyzed": 0, "transactions_with_breaches": 0, "transactions_with_elevated": 0}}
        if avg_tmp and runinfo.get("test_start_time") and runinfo.get("steady_state_start_time") and runinfo.get("steady_state_end_time"):
            avg_rt = parse_avg_response_time(
                file_path=avg_tmp,
                test_start_time=runinfo["test_start_time"],
                steady_state_start_time=runinfo["steady_state_start_time"],
                steady_state_end_time=runinfo["steady_state_end_time"],
            )
            degradation = find_degradation_windows(avg_rt, sla, name_map)

        trace_summary = parse_trace_summary(trace_summary_tmp)
        trace_calls = parse_trace_calls(trace_calls_tmp)
        combined_spans = parse_combined_spans(combined_spans_tmp)

        trace_matches = match_transactions_to_traces(
            trace_summary=trace_summary,
            trace_calls=trace_calls,
            combined_spans=combined_spans,
            sla=sla,
            violations=violations,
            degradation=degradation,
            steady_state_start=runinfo.get("steady_state_start_time"),
            steady_state_end=runinfo.get("steady_state_end_time"),
        )

        utilization = parse_resource_utilization(resource_util_tmp) if resource_util_tmp else {"services": {}}
        problems = parse_service_problems(service_problems_tmp) if service_problems_tmp else {"services": {}}

        util_analysis = analyze_service_utilization(
            trace_matches=trace_matches,
            utilization_data=utilization,
            problems_data=problems,
            degradation=degradation,
            violations=violations,
            combined_spans=combined_spans,
        )

        rca = assemble_root_cause(
            violations=violations,
            degradation=degradation,
            trace_matches=trace_matches,
            combined_spans=combined_spans,
            utilization=utilization,
            problems=problems,
            sla=sla,
            util_analysis=util_analysis,
        )
        common_causes = assemble_common_causes(rca)

        # key observations use file-path inputs, so provide best-effort fallback.
        if resource_util_tmp and service_problems_tmp:
            key_obs = assemble_key_observations(
                violations_result=violations,
                common_causes=common_causes,
                problems_path=service_problems_tmp,
                util_path=resource_util_tmp,
            )
        else:
            key_obs = {
                "test_health": {
                    "total_transactions": len(violations.get("violations", [])) + len(violations.get("passing", [])),
                    "total_violations": len(violations.get("violations", [])),
                    "passing": len(violations.get("passing", [])),
                    "rt_violations": sum(1 for v in violations.get("violations", []) if v.get("rt_breach")),
                    "throughput_violations": sum(1 for v in violations.get("violations", []) if v.get("throughput_breach")),
                    "both_violations": sum(1 for v in violations.get("violations", []) if v.get("rt_breach") and v.get("throughput_breach")),
                    "complete_failures": sum(1 for v in violations.get("violations", []) if v.get("category") == "COMPLETE_FAILURE"),
                },
                "critical_methods": common_causes[:3],
                "dt_problems": [],
                "utilization_alerts": [],
            }

        return {
            "status": "success",
            "session_id": session_id,
            "resolved_blobs": resolved,
            "sla_check": violations,
            "degradation": degradation,
            "trace_matches": trace_matches,
            "util_analysis": util_analysis,
            "rca": rca,
            "common_causes": common_causes,
            "key_obs": key_obs,
        }

    except Exception as exc:
        logger.error("analyze_sla_rca_from_blob_async failed for session %s: %s", session_id, exc, exc_info=True)
        return {
            "status": "failed",
            "session_id": session_id,
            "error": str(exc),
        }
    finally:
        for tmp in [
            runinfo_tmp,
            sla_tmp,
            steady_tmp,
            avg_tmp,
            trace_summary_tmp,
            trace_calls_tmp,
            combined_spans_tmp,
            resource_util_tmp,
            service_problems_tmp,
        ]:
            if tmp and os.path.exists(tmp):
                os.unlink(tmp)