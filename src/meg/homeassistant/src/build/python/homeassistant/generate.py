from collections.abc import Hashable
from typing import Any

import yaml

from asystem import *

DIR_ROOT = abspath(join(dirname(realpath(__file__)), "../../../.."))

if __name__ == "__main__":
    env = load_bootstrap_env()
    metadata_hass_df = load_bootstrap_entities()

    write_container_bootstrap(working_dir=join(DIR_ROOT, "src/main/resources/data"))
    write_container_healthchecks(working_dir=join(DIR_ROOT, "src/main/resources/data"))
    write_container_backup()
    write_container_restore()
    write_container_restart()

    hass_document = dialects.influxdb.Discover(label="Home Assistant").document()
    if hass_document is not None:
        levelled_dicts = {row["unique_id"]: row.dropna().to_dict() for _, row in metadata_hass_df[metadata_hass_df["levels_better"].notna() & metadata_hass_df["unique_id"].notna()].iterrows()}
        levelled_found = set()
        for hass_relation in hass_document.relations:
            hass_entities = {entity for dimension in hass_relation.dimensions if dimension.key == "entity_id" for entity in dimension.entities}
            hass_value = next((measure for measure in hass_relation.measures if measure.key == "value"), None)
            hass_levelled = {unique_id: levels for unique_id, levels in levelled_dicts.items() if unique_id in hass_entities}
            if hass_value is None or not hass_levelled:
                continue
            for unique_id, levels in hass_levelled.items():
                if not pd.api.types.is_bool(levels.get("levels_inclusive", True)):
                    raise ValueError(f"Build generate script [homeassistant] entity [{unique_id}] levels_inclusive [{levels['levels_inclusive']}] is not TRUE or FALSE")
            hass_better = {levels["levels_better"] for levels in hass_levelled.values()}
            hass_inclusive = {bool(levels.get("levels_inclusive", True)) for levels in hass_levelled.values()}
            if len(hass_better) > 1 or len(hass_inclusive) > 1:
                raise ValueError(f"Build generate script [homeassistant] relation [{hass_relation.path}] entities [{','.join(sorted(hass_levelled))}] disagree on levels_better or levels_inclusive")
            hass_value.levels = SchemaDatabaseLevels(
                better=hass_better.pop(),
                inclusive=hass_inclusive.pop(),
                entities={
                    unique_id: SchemaDatabaseBounds(float(levels["levels_amber"]) if "levels_amber" in levels else None, float(levels["levels_red"]) if "levels_red" in levels else None)
                    for unique_id, levels in sorted(hass_levelled.items())
                },
            )
            levelled_found.update(hass_levelled)
        for unique_id in sorted(set(levelled_dicts) - levelled_found):
            print(f"Build generate script [homeassistant] entity [{unique_id}] has levels but no homeassistant measurement with a value, run [fab generate] once it has written")
    write_schema_database(hass_document)

    # Verify entity IDs
    metadata_verify_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] != "_")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["unique_id"].str.len() > 0)
    ]
    metadata_verify_dicts = [row.dropna().to_dict() for index, row in metadata_verify_df.iterrows()]
    for metadata_verify_dict in metadata_verify_dicts:
        try:
            state_response = get(
                "http://{}:{}/api/states/{}.{}".format(env["HOMEASSISTANT_SERVICE_PROD"], env["HOMEASSISTANT_HTTP_PORT"], metadata_verify_dict["entity_namespace"], metadata_verify_dict["unique_id"]),
                headers={
                    "Authorization": "Bearer {}".format(env["HOMEASSISTANT_API_TOKEN"]),
                    "content-type": "application/json",
                },
            )
            if state_response.status_code == 200:
                hours_since_update = (
                    time.time() - (time.mktime(datetime.datetime.strptime(state_response.json()["last_updated"].split("+")[0], "%Y-%m-%dT%H:%M:%S.%f").timetuple()) + 8 * 60 * 60)
                ) / (60 * 60)
                if hours_since_update > 6:
                    print(
                        "Build generate script [homeassistant] entity metadata [{}.{}] not recently updated, [{:.1f}] hours".format(
                            metadata_verify_dict["entity_namespace"], metadata_verify_dict["unique_id"], hours_since_update
                        ),
                        file=sys.stderr if "hass_display_mode" in metadata_verify_dict and metadata_verify_dict["entity_namespace"] == "sensor" else sys.stdout,
                    )
                else:
                    print("Build generate script [homeassistant] entity metadata [{}.{}] verified".format(metadata_verify_dict["entity_namespace"], metadata_verify_dict["unique_id"]))
            else:
                if ("hass_display_mode" in metadata_verify_dict and metadata_verify_dict["entity_namespace"] != "action") or metadata_verify_dict["unique_id"].startswith("template_"):
                    print(
                        "Build generate script [homeassistant] entity metadata [{}.{}] not found".format(metadata_verify_dict["entity_namespace"], metadata_verify_dict["unique_id"]), file=sys.stderr
                    )
        except Exception as exception:
            print(f"Build generate script [homeassistant] could not connect to HASS with error [{exception}]")
    try:
        states_response = get(
            "http://{}:{}/api/states".format(env["HOMEASSISTANT_SERVICE_PROD"], env["HOMEASSISTANT_HTTP_PORT"]),
            headers={
                "Authorization": "Bearer {}".format(env["HOMEASSISTANT_API_TOKEN"]),
                "content-type": "application/json",
            },
            timeout=30,
        )
        for state in states_response.json() if states_response.status_code == 200 else []:
            if re.fullmatch(r"(\w+)\.template_\1(_\d+)?", state["entity_id"]):
                print("Build generate script [homeassistant] entity [{}] has an auto generated id, pin it with a default_entity_id and re-register it".format(state["entity_id"]), file=sys.stderr)
    except Exception as exception:
        print(f"Build generate script [homeassistant] could not connect to HASS with error [{exception}]")

    # Build customise YAML
    metadata_customise_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] != "_")
        & (metadata_hass_df["device_via_device"] != "Action")
        & (metadata_hass_df["device_via_device"] != "Powercalc Proxy")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["friendly_name"].str.len() > 0)
        & (metadata_hass_df["entity_domain"].str.len() > 0)
    ]
    energy_powercalc_labels = {
        "power": "Current Power",
        "energy": "Total Energy",
    }
    energy_tplink_labels = {
        "current": "Current Amperage",
        "voltage": "Current Voltage",
        "current_consumption": "Current Power",
        "energy": "Total Energy",
        "total_consumption": "Total Energy (Plug)",
        "today_s_consumption": "Total Energy Daily (Plug)",
    }
    energy_meter_labels = {
        "daily": "Total Energy Daily",
        "weekly": "Total Energy Hept-Daily",
        "monthly": "Total Energy Monthly",
        "yearly": "Total Energy Yearly",
    }
    metadata_customise_dicts = [row.dropna().to_dict() for index, row in metadata_customise_df.iterrows()]

    def _add_energy_plug(unique_id, friendly_name, icon=None):
        energy_plug_already_customised = False
        for energy_plug_to_customise in metadata_customise_dicts:
            if unique_id == energy_plug_to_customise["unique_id"]:
                energy_plug_already_customised = True
                break
        if not energy_plug_already_customised:
            energy_plug_dict: dict[Hashable, Any] = {"entity_namespace": "sensor", "unique_id": unique_id, "friendly_name": friendly_name}
            if icon is not None:
                energy_plug_dict["icon"] = icon
            metadata_customise_dicts.extend([energy_plug_dict])

    energy_plugs = []
    metadata_customise_df = metadata_hass_df[(metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["device_via_device"] == "Tasmota")]
    for _, metadata_hass_row in metadata_customise_df.iterrows():
        if metadata_hass_row["unique_id"].endswith("_energy_total"):
            energy_plugs.append(metadata_hass_row["unique_id"].replace("_energy_total", ""))
            for energy_meter_label in energy_meter_labels:
                _add_energy_plug("{}_{}".format(metadata_hass_row["unique_id"], energy_meter_label), energy_meter_labels[energy_meter_label], "mdi:counter")
    for _, metadata_hass_row in metadata_customise_df.iterrows():
        if metadata_hass_row["entity_namespace"] != "sensor" and metadata_hass_row["unique_id"] not in energy_plugs:
            for energy_sensor_label in energy_powercalc_labels:
                _add_energy_plug("{}_{}".format(metadata_hass_row["unique_id"], energy_sensor_label), energy_powercalc_labels[energy_sensor_label])
            for energy_meter_label in energy_meter_labels:
                _add_energy_plug("{}_energy_{}".format(metadata_hass_row["unique_id"], energy_meter_label), energy_meter_labels[energy_meter_label], "mdi:counter")
    metadata_customise_df = metadata_hass_df[(metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["device_via_device"] == "TPLink")]
    for _, metadata_hass_row in metadata_customise_df.iterrows():
        for energy_sensor_label in energy_tplink_labels:
            _add_energy_plug(
                "{}_{}".format(metadata_hass_row["unique_id"], energy_sensor_label), energy_tplink_labels[energy_sensor_label], "mdi:counter" if energy_sensor_label == "today_s_consumption" else None
            )
        for energy_meter_label in energy_meter_labels:
            _add_energy_plug("{}_energy_{}".format(metadata_hass_row["unique_id"], energy_meter_label), energy_meter_labels[energy_meter_label], "mdi:counter")
    metadata_customise_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] != "TPLink")
        & (metadata_hass_df["device_via_device"] != "Tasmota")
        & (metadata_hass_df["powercalc_enable"] == "True")
    ]
    for _, metadata_hass_row in metadata_customise_df.iterrows():
        metadata_hass_friendly_name_suffix = ""
        metadata_hass_unique_id = metadata_hass_row["unique_id"]
        if "powercalc_config" in metadata_hass_row and isinstance(metadata_hass_row["powercalc_config"], str) and metadata_hass_row["powercalc_config"].startswith("name:"):
            metadata_hass_unique_id_name = metadata_hass_row["powercalc_config"].split("\n")[0].replace("name:", "").strip().replace(" ", "_").lower()
            if metadata_hass_unique_id != metadata_hass_unique_id_name:
                metadata_hass_unique_id = metadata_hass_unique_id_name
                metadata_hass_friendly_name_suffix = " ({})".format(metadata_hass_row["entity_namespace"].title())
        for energy_sensor_label in energy_powercalc_labels:
            _add_energy_plug(f"{metadata_hass_unique_id}_{energy_sensor_label}", energy_powercalc_labels[energy_sensor_label] + metadata_hass_friendly_name_suffix)
        for energy_meter_label in energy_meter_labels:
            _add_energy_plug(f"{metadata_hass_unique_id}_energy_{energy_meter_label}", energy_meter_labels[energy_meter_label] + metadata_hass_friendly_name_suffix, "mdi:counter")
    metadata_customise_df = metadata_hass_df[(metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["powercalc_enable"] == "True")]
    for _, metadata_hass_row in metadata_customise_df.iterrows():
        for energy_group in [
            "powercalc_group_1",
            "powercalc_group_2",
            "powercalc_group_3",
            "powercalc_group_4",
        ]:
            if energy_group in metadata_hass_row and isinstance(metadata_hass_row[energy_group], str):
                energy_group_unique_id = metadata_hass_row[energy_group].replace(" &", "").replace(" ", "_").lower()
                for energy_sensor_label in energy_powercalc_labels:
                    _add_energy_plug(f"{energy_group_unique_id}_{energy_sensor_label}", f"{metadata_hass_row[energy_group]} {energy_powercalc_labels[energy_sensor_label]}")
                for energy_meter_label in energy_meter_labels:
                    _add_energy_plug(f"{energy_group_unique_id}_energy_{energy_meter_label}", f"{metadata_hass_row[energy_group]} {energy_meter_labels[energy_meter_label]}", "mdi:counter")
    metadata_customise_path = abspath(join(DIR_ROOT, "src/main/resources/data/customise.yaml"))
    with open(metadata_customise_path, "w") as metadata_customise_file:
        metadata_customise_file.write(
            """
################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
################################################################################
        """.strip()
            + "\n"
        )
        for metadata_customise_dict in metadata_customise_dicts:
            metadata_customise_file.write(
                """
{}.{}:
  friendly_name: '{}'
            """.format(
                    metadata_customise_dict["entity_namespace"],
                    metadata_customise_dict["unique_id"],
                    metadata_customise_dict["friendly_name"],
                ).strip()
                + "\n"
            )
            if "icon" in metadata_customise_dict:
                metadata_customise_file.write(
                    "  "
                    + """
  icon: '{}'
                """.format(
                        metadata_customise_dict["icon"],
                    ).strip()
                    + "\n"
                )
            if "unit_of_measurement" in metadata_customise_dict:
                metadata_customise_file.write(
                    "  "
                    + """
  unit_of_measurement: '{}'
                """.format(
                        metadata_customise_dict["unit_of_measurement"],
                    ).strip()
                    + "\n"
                )
        print(f"Build generate script [homeassistant] entity metadata persisted to [{metadata_customise_path}]")

    # Build compensation YAML
    metadata_compensation_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["linked_entity"].str.len() > 0)
        & (metadata_hass_df["compensation_curve"].str.len() > 0)
    ]
    metadata_compensation_dicts = [row.dropna().to_dict() for index, row in metadata_compensation_df.iterrows()]
    metadata_compensation_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/compensation.yaml"))
    with open(metadata_compensation_path, "w") as metadata_compensation_file:
        metadata_compensation_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
compensation:
        """.strip()
            + "\n"
        )
        metadata_compensation_file.writelines(
            "  "
            + """
  #####################################################################################
  {}:
    unique_id: {}
    source: sensor.{}
    precision: 1
    data_points:{}
            """.format(
                metadata_compensation_dict["linked_entity"],
                metadata_compensation_dict["linked_entity"],
                metadata_compensation_dict["unique_id"],
                "\n      - " + metadata_compensation_dict["compensation_curve"].replace("],[", "]\n      - ["),
            ).strip()
            + "\n"
            for metadata_compensation_dict in metadata_compensation_dicts
        )
        metadata_compensation_file.write(
            "  "
            + """
  #####################################################################################
        """.strip()
            + "\n"
        )
        print(f"Build generate script [homeassistant] entity compensation persisted to [{metadata_compensation_path}]")

        # Build inputs YAML
        metadata_inputs_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0)
            & (metadata_hass_df["entity_status"] == "Enabled")
            & (metadata_hass_df["entity_namespace"] == "input_boolean")
            & (metadata_hass_df["unique_id"].str.len() > 0)
            & (metadata_hass_df["friendly_name"].str.len() > 0)
            & (metadata_hass_df["entity_domain"] == "Routines")
        ]
        metadata_inputs_dicts = [row.dropna().to_dict() for index, row in metadata_inputs_df.iterrows()]
        metadata_inputs_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/inputs.yaml"))
        with open(metadata_inputs_path, "w") as metadata_inputs_file:
            metadata_inputs_file.write(
                """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
input_boolean:
            """.strip()
                + "\n"
            )
            metadata_inputs_file.writelines(
                "  "
                + """
  #####################################################################################
  {}:
    name: {}
    initial: off
                """.format(
                    metadata_inputs_dict["unique_id"],
                    metadata_inputs_dict["friendly_name"],
                ).strip()
                + "\n"
                for metadata_inputs_dict in metadata_inputs_dicts
            )
            metadata_inputs_file.write(
                """
#######################################################################################
                """.strip()
                + "\n"
            )

    # Build network devices JSON
    metadata_network_devices_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] == "TPLink")
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["connection_ip"].str.len() > 0)
    ][["name", "device_manufacturer", "device_model", "connection_vlan", "connection_ip", "connection_mac"]].rename(
        columns={
            "name": "Name",
            "device_manufacturer": "Manufacturer",
            "device_model": "Model",
            "connection_vlan": "VLAN",
            "connection_ip": "IP",
            "connection_mac": "MAC",
        }
    )
    metadata_network_devices_dicts = [row.dropna().to_dict() for index, row in metadata_network_devices_df.iterrows()]
    metadata_network_devices_dicts = sorted(metadata_network_devices_dicts, key=lambda metadata_network_devices_dict: metadata_network_devices_dict["IP"])
    metadata_network_devices_path = abspath(join(DIR_ROOT, "src/main/resources/data/network_devices.json"))
    with open(metadata_network_devices_path, "w") as metadata_network_devices_file:
        metadata_network_devices_file.write(json.dumps(metadata_network_devices_dicts, indent=2))

    # Build control YAML
    metadata_control_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] == "Tasmota")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["entity_namespace"] != "sensor")
        & (metadata_hass_df["unique_id"].str.len() > 0)
    ]
    metadata_control_dicts = {}
    for _, metadata_hass_row in metadata_control_df.iterrows():
        if metadata_hass_row["entity_namespace"] not in metadata_control_dicts:
            metadata_control_dicts[metadata_hass_row["entity_namespace"]] = {}
        metadata_control_state = (
            "on"
            if metadata_hass_row["entity_namespace"] == "switch"
            and "tasmota_device_config" in metadata_hass_row
            and "PowerOnState" in json.loads(metadata_hass_row["tasmota_device_config"])
            and json.loads(metadata_hass_row["tasmota_device_config"])["PowerOnState"] == 1
            else "off"
        )
        if metadata_control_state not in metadata_control_dicts[metadata_hass_row["entity_namespace"]]:
            metadata_control_dicts[metadata_hass_row["entity_namespace"]][metadata_control_state] = []
        metadata_control_dicts[metadata_hass_row["entity_namespace"]][metadata_control_state].append(metadata_hass_row["unique_id"])
    metadata_control_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/control.yaml"))
    with open(metadata_control_path, "w") as metadata_control_file:
        metadata_control_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
fan:
  - platform: group
    name: Deck Fan
    unique_id: deck_fan
    entities:
      - fan.deck_east_fan
      - fan.deck_west_fan
        """.strip()
            + "\n"
        )
        metadata_control_file.write(
            """
#######################################################################################
            """.strip()
            + "\n"
        )

        # Build HASS integration YAML
        metadata_alias_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0)
            & (metadata_hass_df["entity_status"] == "Enabled")
            & (metadata_hass_df["entity_namespace"].str.len() > 0)
            & (metadata_hass_df["unique_id"].str.len() > 0)
            & (metadata_hass_df["entity_namespace"].str.len() > 0)
            & (metadata_hass_df["google_aliases"].str.len() > 0)
            & (metadata_hass_df["device_suggested_area"].str.len() > 0)
        ]
        metadata_alias_dicts = [row.dropna().to_dict() for index, row in metadata_alias_df.iterrows()]
        metadata_alias_path = abspath(join(DIR_ROOT, "src/main/resources/data/hass-entities.yaml"))
        with open(metadata_alias_path, "w") as metadata_alias_file:
            metadata_alias_file.write(
                """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
            """.strip()
                + "\n"
            )
            for metadata_alias_dict in metadata_alias_dicts:
                metadata_alias_room = metadata_alias_dict["suggested_area_override"] if "suggested_area_override" in metadata_alias_dict else metadata_alias_dict["device_suggested_area"]
                metadata_alias_room_name = (
                    metadata_alias_dict["suggested_area_override_name"] if "suggested_area_override_name" in metadata_alias_dict else metadata_alias_dict["device_suggested_area"]
                )
                metadata_alias_aliases = ["{}{}{}".format(metadata_alias_room_name, "" if alias.startswith("s ") else " ", alias) for alias in metadata_alias_dict["google_aliases"].split(",")]
                metadata_alias_name = metadata_alias_aliases.pop(0)
                metadata_alias_aliases.extend(metadata_alias_dict["google_aliases"].split(","))
                metadata_alias_file.write(
                    """
{}.{}:
  name: {}
  aliases: {}
  room: {}
                    """.format(
                        metadata_alias_dict["entity_namespace"],
                        metadata_alias_dict["unique_id"],
                        metadata_alias_name,
                        metadata_alias_aliases,
                        metadata_alias_room,
                    ).strip()
                    + "\n"
                )
            metadata_alias_file.write(
                """
#######################################################################################
                """.strip()
                + "\n"
            )

        # Build proxy YAML
        metadata_proxy_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0)
            & (metadata_hass_df["entity_status"] == "Enabled")
            & (metadata_hass_df["device_via_device"] == "Proxy")
            & (metadata_hass_df["entity_namespace"] == "sensor")
            & (metadata_hass_df["unique_id"].str.len() > 0)
            & (metadata_hass_df["friendly_name"].str.len() > 0)
            & (metadata_hass_df["linked_entity"].str.len() > 0)
            & (metadata_hass_df["device_class"].str.len() > 0)
            & (metadata_hass_df["device_class"].str.len() > 0)
            & (metadata_hass_df["unit_of_measurement"].str.len() > 0)
        ]
        metadata_proxy_dicts = [row.dropna().to_dict() for index, row in metadata_proxy_df.iterrows()]
        metadata_proxy_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/proxy.yaml"))
        with open(metadata_proxy_path, "w") as metadata_proxy_file:
            metadata_proxy_file.write(
                """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
template:
  #####################################################################################
  - sensor:
            """.strip()
                + "\n"
            )
            for metadata_proxy_dict in metadata_proxy_dicts:
                metadata_proxy_file.write(
                    "      "
                    + """
      #################################################################################
      - unique_id: {}
        default_entity_id: sensor.{}
        device_class: {}
        state_class: {}
        unit_of_measurement: "{}"
        state: '{{{{ states("sensor.{}") | float(None) }}}}'
                    """.format(
                        metadata_proxy_dict["unique_id"].replace("template_", ""),
                        metadata_proxy_dict["unique_id"],
                        metadata_proxy_dict["device_class"],
                        metadata_proxy_dict["state_class"],
                        metadata_proxy_dict["unit_of_measurement"],
                        metadata_proxy_dict["linked_entity"],
                    ).strip()
                    + "\n"
                )
                if "linked_availability" in metadata_proxy_dict:
                    metadata_proxy_file.write(
                        "        "
                        + """
        availability: >-
          {{{{ is_state('{}', 'on') and states('sensor.{}') | float(-1) >= 0 }}}}
                        """.format(
                            metadata_proxy_dict["linked_availability"],
                            metadata_proxy_dict["linked_entity"],
                        ).strip()
                        + "\n"
                    )
            metadata_proxy_file.write(
                """
#######################################################################################
                """.strip()
                + "\n"
            )

    # Build media YAML
    metadata_media_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & ((metadata_hass_df["device_via_device"] == "Google") | (metadata_hass_df["device_via_device"] == "Sonos"))
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["connection_ip"].str.len() > 0)
    ]
    metadata_media_google_dicts = [row.dropna().to_dict() for index, row in metadata_media_df.query("device_via_device == 'Google'").iterrows()]
    metadata_media_sonos_dicts = [row.dropna().to_dict() for index, row in metadata_media_df.query("device_via_device == 'Sonos'").iterrows()]
    metadata_media_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/media.yaml"))
    with open(metadata_media_path, "w") as metadata_media_file:
        metadata_media_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
        """.strip()
            + "\n"
        )
        metadata_media_file.write(
            """
# NOTE: Use for populating the Google Cast UI integration 'known_hosts' field 
# cast:
#  known_hosts: {}
        """.format(",".join(sorted(map(str, [metadata_media_dict["connection_ip"] for metadata_media_dict in metadata_media_google_dicts])))).strip()
            + "\n"
        )
        metadata_media_file.write(
            """
#######################################################################################


#######################################################################################
# TODO: Disable TV while broken
#wake_on_lan:
#automation:
#  - id: media_lounge_tv_on
#    alias: "Media: Turn on lounge TV"
#    triggers:
#      - trigger: webostv.turn_on
#        entity_id: media_player.lg_webos_tv
#    actions:
#      # wakeonlan -i 10.0.4.255 -p 9 4c:ba:d7:bf:94:d0 works!
#      - action: wake_on_lan.send_magic_packet
#        data:
#          mac: 4c:ba:d7:bf:94:d0
#          broadcast_address: 10.0.4.255
#          broadcast_port: 9
#######################################################################################


#######################################################################################
sonos:
  media_player:
    hosts:
        """.strip()
            + "\n"
        )
        metadata_media_file.writelines(
            "      "
            + """
      - {}
            """.format(metadata_media_sonos_dict["connection_ip"]).strip()
            + "\n"
            for metadata_media_sonos_dict in sorted(metadata_media_sonos_dicts, key=lambda metadata_media_sonos_dicts: metadata_media_sonos_dicts["connection_ip"])
        )
        metadata_media_file.write(
            """      
#######################################################################################
            """.strip()
            + "\n"
        )

        # Build security YAML
        metadata_lock_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["entity_namespace"] == "lock") & (metadata_hass_df["unique_id"].str.len() > 0)
        ]
        metadata_lock_dicts = [row.dropna().to_dict() for index, row in metadata_lock_df.iterrows()]
        metadata_contact_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["device_model"] == "SNZB-04") & (metadata_hass_df["unique_id"].str.len() > 0)
        ]
        metadata_contact_dicts = [row.dropna().to_dict() for index, row in metadata_contact_df.iterrows()]
        metadata_locks_all_locked_template = " and ".join(["states('lock.{}') == 'locked'".format(metadata_lock_dict["unique_id"]) for metadata_lock_dict in metadata_lock_dicts])
        metadata_locks_some_locked_template = " or ".join(["states('lock.{}') == 'locked'".format(metadata_lock_dict["unique_id"]) for metadata_lock_dict in metadata_lock_dicts])
        metadata_locks_some_unlocked_template = " or ".join(["states('lock.{}') == 'unlocked'".format(metadata_lock_dict["unique_id"]) for metadata_lock_dict in metadata_lock_dicts])
        metadata_state_all_on_template = " and ".join(
            ["states('binary_sensor.template_{}') == 'on'".format(metadata_lock_dict["unique_id"].replace("_lock", "_state")) for metadata_lock_dict in metadata_lock_dicts]
        )
        metadata_security_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/security.yaml"))
        with open(metadata_security_path, "w") as metadata_security_file:
            metadata_security_file.write(
                """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
stream:
#######################################################################################
input_boolean:
  #####################################################################################
  home_security_triggered:
    name: Security triggered flag
    initial: false
            """.strip()
                + "\n"
            )
            metadata_security_file.writelines(
                "  "
                + """
  #####################################################################################
  {}:
    name: {} Security
               """.format(
                    metadata_lock_dict["unique_id"] + "_security",
                    metadata_lock_dict["unique_id"].replace("_", " ").title(),
                ).strip()
                + "\n"
                for metadata_lock_dict in metadata_lock_dicts
            )
            metadata_security_file.write(
                """
#######################################################################################
template:
  #####################################################################################
  - binary_sensor:
            """.strip()
                + "\n"
            )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_lock = metadata_lock_dict["unique_id"]
                metadata_contact = "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_sensor_contact_last")
                metadata_security_file.write(
                    "      "
                    + """
      #################################################################################
      - unique_id: {}
        default_entity_id: binary_sensor.template_{}
        icon: >-
          {{% if states('binary_sensor.{}') == 'off' and states('lock.{}') == 'locked' %}}
            mdi:shield-lock
          {{% else %}}
            mdi:shield-lock-open
          {{% endif %}}
        state: >-
          {{% if states('binary_sensor.{}') == 'off' and states('lock.{}') == 'locked' %}}
            on
          {{% else %}}
            off
          {{% endif %}}
               """.format(
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_contact,
                        metadata_lock,
                        metadata_contact,
                        metadata_lock,
                    ).strip()
                    + "\n"
                )
            metadata_security_file.writelines(
                "      "
                + """
      #################################################################################
      - unique_id: {}
        default_entity_id: binary_sensor.{}
        device_class: door
        state: >-
          {{% if states('binary_sensor.{}') not in ['unavailable', 'unknown', 'none', 'n/a'] %}}
            {{{{ states('binary_sensor.{}') }}}}
          {{% else %}}
            {{{{ states('binary_sensor.{}') }}}}
          {{% endif %}}
                """.format(
                    metadata_contact_dict["unique_id"].replace("template_", ""),
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_last", "").lower(),
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_last", "").lower(),
                    metadata_contact_dict["unique_id"],
                ).strip()
                + "\n"
                for metadata_contact_dict in metadata_contact_dicts
            )
            metadata_security_file.write(
                "  "
                + """
  #####################################################################################
  - sensor:
            """.strip()
                + "\n"
            )
            metadata_security_file.writelines(
                "      "
                + """
      #################################################################################
      - unique_id: {}
        default_entity_id: sensor.{}
        device_class: battery
        state_class: measurement
        unit_of_measurement: "%"
        state: >-
          {{% if states('sensor.{}') not in ['unavailable', 'unknown', 'none', 'n/a'] %}}
            {{{{ states('sensor.{}') | int(None) }}}}
          {{% else %}}
            {{{{ states('sensor.{}') | int(None) }}}}
          {{% endif %}}
                """.format(
                    metadata_contact_dict["unique_id"].replace("contact", "battery").replace("template_", ""),
                    metadata_contact_dict["unique_id"].replace("contact", "battery"),
                    metadata_contact_dict["unique_id"].replace("contact", "battery").replace("template_", "").replace("_last", "").lower(),
                    metadata_contact_dict["unique_id"].replace("contact", "battery").replace("template_", "").replace("_last", "").lower(),
                    metadata_contact_dict["unique_id"].replace("contact", "battery"),
                ).strip()
                + "\n"
                for metadata_contact_dict in metadata_contact_dicts
            )
            metadata_security_file.write(
                f"""
#######################################################################################
automation:
  #####################################################################################
  - id: routine_home_security_check_on
    alias: "Routine: Attempt to put Home into Secure mode at regular intervals"
    mode: queued
    triggers:
      - trigger: time_pattern
        minutes: 15
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ states('input_boolean.home_security') == 'off' }}}}
        then:
          - action: input_boolean.turn_on
            entity_id: input_boolean.home_security
  #####################################################################################
  - id: routine_home_security_on
    alias: "Routine: Put Home into Secure mode"
    mode: queued
    triggers:
      - trigger: state
        entity_id: input_boolean.home_security
        to: 'on'
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ {metadata_locks_some_unlocked_template} }}}}
        then:
          - action: input_boolean.turn_on
            entity_id: input_boolean.home_security_triggered
          - delay: '00:00:01'
          - action: input_boolean.turn_off
            entity_id: input_boolean.home_security
        else:
          - action: input_boolean.turn_off
            entity_id: input_boolean.home_security_triggered
      - action: input_boolean.turn_on
        entity_id:
            """.strip()
                + "\n"
            )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "          "
                    + """
          - input_boolean.{}                
                """.format(
                        metadata_lock_dict["unique_id"] + "_security",
                    ).strip()
                    + "\n"
                )
            metadata_security_file.write(
                "  "
                + """
  #####################################################################################
  - id: routine_home_security_off
    alias: "Routine: Take Home out of Secure mode"
    mode: queued
    triggers:
      - trigger: state
        entity_id: input_boolean.home_security
        to: 'off'
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ states('input_boolean.home_security_triggered') == 'on' }}}}
        then:
          - action: input_boolean.turn_off
            entity_id: input_boolean.home_security_triggered
        else:
          - action: input_boolean.turn_off
            entity_id:
            """.format().strip()
                + "\n"
            )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "              "
                    + """
              - input_boolean.{}
                """.format(
                        metadata_lock_dict["unique_id"] + "_security",
                    ).strip()
                    + "\n"
                )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_all_on
    alias: "Routine: {} all on"
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.{}
        to: 'on'
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ {} }}}}
        then:
          - action: input_boolean.turn_on
            entity_id: input_boolean.home_security
                """.format(
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"].replace("_lock", "_state").replace("_", " ").title(),
                        "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_state_all_on_template,
                    ).strip()
                    + "\n"
                )
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_all_off
    alias: "Routine: {} all off"
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.{}
        to: 'off'
    actions:
      - action: input_boolean.turn_on
        entity_id: input_boolean.home_security_triggered
      - action: input_boolean.turn_off
        entity_id: input_boolean.home_security
                """.format(
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"].replace("_lock", "_state").replace("_", " ").title(),
                        "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                    ).strip()
                    + "\n"
                )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_security_on
    alias: "Routine: Put {} into Secure mode"
    mode: queued
    triggers:
      - trigger: state
        entity_id: input_boolean.{}_security
        to: 'on'
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ states('lock.{}') == 'unlocked' }}}}
        then:
          - delay: '00:00:01'
          - action: input_boolean.turn_off
            entity_id: input_boolean.{}_security
      - if:
          - condition: template
            value_template: >-
              {{{{ states('binary_sensor.{}') == 'off' and states('lock.{}') == 'unlocked' }}}}
        then:
          - action: lock.lock
            entity_id: lock.{}
                """.format(
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"].replace("_", " ").title(),
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"],
                        "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_sensor_contact_last"),
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"],
                    ).strip()
                    + "\n"
                )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_security_off
    alias: "Routine: Take {} out of Secure mode"
    mode: queued
    triggers:
      - trigger: state
        entity_id: input_boolean.{}_security
        to: 'off'
    actions:
      - if:
          - condition: template
            value_template: >-
              {{{{ states('lock.{}') == 'locked' }}}}
        then:
          - action: lock.unlock
            entity_id: lock.{}
                """.format(
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"].replace("_", " ").title(),
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"],
                        metadata_lock_dict["unique_id"],
                    ).strip()
                    + "\n"
                )
            metadata_security_file.writelines(
                "  "
                + """
  #####################################################################################
  - id: routine_{}_on
    alias: "Routine: {} on"
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.{}
        to: 'off'
    actions:
      - delay: '00:00:01'
      - if:
          - condition: template
            value_template: >-
              {{{{ states('binary_sensor.{}') == 'off' and states('lock.{}') == 'unlocked' }}}}
        then:
          - action: lock.lock
            entity_id: lock.{}
      - delay: '00:00:01'
      - if:
          - condition: template
            value_template: >-
              {{{{ states('binary_sensor.{}') == 'off' and states('lock.{}') == 'unlocked' }}}}
        then:
          - action: lock.lock
            entity_id: lock.{}
      - delay: '00:00:01'
      - if:
          - condition: template
            value_template: >-
              {{{{ states('binary_sensor.{}') == 'off' and states('lock.{}') == 'unlocked' }}}}
        then:
          - action: lock.lock
            entity_id: lock.{}
                """.format(
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"].replace("_", " ").title(),
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                    metadata_contact_dict["unique_id"],
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                    metadata_contact_dict["unique_id"].replace("template_", "").replace("_sensor_contact_last", "_lock"),
                ).strip()
                + "\n"
                for metadata_contact_dict in metadata_contact_dicts
            )
            for metadata_lock_dict in metadata_lock_dicts:
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_on
    alias: "Routine: {} on"
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.{}
        to: 'on'
    actions:
      - action: input_boolean.turn_on
        entity_id: input_boolean.{}
                """.format(
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"].replace("_lock", "_state").replace("_", " ").title(),
                        "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"] + "_security",
                    ).strip()
                    + "\n"
                )
                metadata_security_file.write(
                    "  "
                    + """
  #####################################################################################
  - id: routine_{}_off
    alias: "Routine: {} off"
    mode: queued
    triggers:
      - trigger: state
        entity_id: binary_sensor.{}
        to: 'off'
    actions:
      - action: input_boolean.turn_off
        entity_id: input_boolean.{}
                """.format(
                        metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"].replace("_lock", "_state").replace("_", " ").title(),
                        "template_" + metadata_lock_dict["unique_id"].replace("_lock", "_state"),
                        metadata_lock_dict["unique_id"] + "_security",
                    ).strip()
                    + "\n"
                )
            metadata_security_file.write(
                """      
#######################################################################################
                """.strip()
                + "\n"
            )

    # Build lighting YAML
    metadata_lighting_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & ((metadata_hass_df["device_via_device"] == "Phillips") | (metadata_hass_df["device_via_device"] == "IKEA"))
        & ((metadata_hass_df["entity_namespace"].str.len() > 0) & (metadata_hass_df["entity_namespace"] == "light"))
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["friendly_name"].str.len() > 0)
    ]
    metadata_lighting_dicts = [row.dropna().to_dict() for index, row in metadata_lighting_df.iterrows()]
    metadata_lighting_automations_dicts = {}
    for metadata_lighting_dict in metadata_lighting_dicts:
        if "linked_entity" in metadata_lighting_dict:
            if metadata_lighting_dict["linked_entity"] not in metadata_lighting_automations_dicts:
                metadata_lighting_automations_dicts[metadata_lighting_dict["linked_entity"]] = []
            metadata_lighting_automations_dicts[metadata_lighting_dict["linked_entity"]].append(metadata_lighting_dict)
    metadata_lighting_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/lighting.yaml"))
    with open(metadata_lighting_path, "w") as metadata_lighting_file:
        metadata_lighting_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
adaptive_lighting:
        """.strip()
            + "\n"
        )
        for automation_name in metadata_lighting_automations_dicts:
            metadata_lighting_file.write(
                "  "
                + """
  #####################################################################################
  - name: {}
    interval: 30
    transition: 20
    min_brightness: {}
    max_brightness: 100
    min_color_temp: {}
    max_color_temp: {}
    only_once: false
    take_over_control: true
    detect_non_ha_changes: true
    lights:
        """.format(
                    automation_name.replace("switch.adaptive_lighting_", ""),
                    "1" if "dimming" in automation_name else "100",
                    "2700" if "narrowband" in automation_name else "2500",
                    "4000" if "narrowband" in automation_name else "5500",
                ).strip()
                + "\n"
            )
            metadata_lighting_file.writelines(
                "      "
                + """
        - light.{}
                  """.format(
                    metadata_lighting_group_dict["unique_id"],
                ).strip()
                + "\n"
                for metadata_lighting_group_dict in metadata_lighting_automations_dicts[automation_name]
            )
        metadata_lighting_file.write(
            "  "
            + """
  #####################################################################################
input_boolean:
  lighting_reset_adaptive_lighting_all:
    name: All
    initial: false
        """.strip()
            + "\n"
        )
        for metadata_lighting_dict in metadata_lighting_dicts:
            metadata_lighting_file.write(
                "  "
                + """
  #####################################################################################
  lighting_reset_adaptive_lighting_{}:
    name: {}
    initial: false
              """.format(
                    metadata_lighting_dict["unique_id"],
                    metadata_lighting_dict["friendly_name"],
                ).strip()
                + "\n"
            )
        metadata_lighting_file.write(
            "  "
            + """
  #####################################################################################
automation:
  #####################################################################################
  - id: lighting_reset_adaptive_lighting_announce
    alias: 'Lighting: Reset Adaptive Lighting on bulb announce'
    mode: single
    triggers:
      - trigger: mqtt
        topic: zigbee/bridge/event
    condition:
      - condition: template
        value_template: '{{ trigger.payload_json.data.friendly_name | regex_search(" Bulb 1$") }}'
    actions:
      ################################################################################
      - variables:
          light: '{{ "light." + (trigger.payload_json.data.friendly_name | regex_replace(" Bulb 1$") | replace(" ", "_") | lower) }}'
          light_reset: '{{ "input_boolean.lighting_reset_adaptive_lighting_" + (light | replace("light.", "")) }}'
      ################################################################################
      - if:
          - condition: template
            value_template: '{{ is_state(light_reset, "off") }}'
        then:
          - action: input_boolean.turn_on
            data_template:
              entity_id: '{{ light_reset }}'
        else:
          - action: light.turn_on
            data_template:
              color_temp: 366
              brightness_pct: 100
              entity_id: '{{ light }}'
        """.strip()
            + "\n"
        )
        metadata_lighting_file.write(
            "  "
            + """
  #####################################################################################
  - id: lighting_reset_adaptive_lighting_for_all_lights
    alias: 'Lighting: Reset Adaptive Lighting for All Lights'
    mode: single
    triggers:
      - trigger: state
        entity_id: input_boolean.lighting_reset_adaptive_lighting_all
        from: 'off'
        to: 'on'
    actions:
        """.strip()
            + "\n"
        )
        for automation_name in metadata_lighting_automations_dicts:
            metadata_lighting_file.write(
                "      "
                + f"""
      - action: switch.turn_off
        entity_id: {automation_name}
      - delay: '00:00:01'
      - action: switch.turn_on
        entity_id: {automation_name}
            """.strip()
                + "\n"
            )
        metadata_lighting_file.write(
            "      "
            + """
      - action: input_boolean.turn_off
        entity_id: input_boolean.lighting_reset_adaptive_lighting_all
        """.strip()
            + "\n"
        )
        for metadata_lighting_dict in metadata_lighting_dicts:
            metadata_lighting_file.write(
                "  "
                + """
  #####################################################################################
  - id: lighting_reset_adaptive_lighting_{}
    alias: "Lighting: Reset Adaptive Lighting on request of {}"
    triggers:
      - trigger: state
        entity_id: input_boolean.lighting_reset_adaptive_lighting_{}
        from: 'off'
        to: 'on'
            """.format(
                    metadata_lighting_dict["unique_id"],
                    metadata_lighting_dict["friendly_name"],
                    metadata_lighting_dict["unique_id"],
                ).strip()
                + "\n"
            )
            reset_double_trigger_timeout = "'00:00:10'"
            if "linked_entity" in metadata_lighting_dict:
                metadata_lighting_file.write(
                    "    "
                    + """
    actions:
      - action: adaptive_lighting.set_manual_control
        data:
          entity_id: {}
          lights: light.{}
          manual_control: false
      - delay: {}
      - action: input_boolean.turn_off
        entity_id: input_boolean.lighting_reset_adaptive_lighting_{}
                """.format(
                        metadata_lighting_dict["linked_entity"],
                        metadata_lighting_dict["unique_id"],
                        reset_double_trigger_timeout,
                        metadata_lighting_dict["unique_id"],
                    ).strip()
                    + "\n"
                )
            else:
                device_config = json.loads(metadata_lighting_dict["zigbee_device_config"]) if "zigbee_device_config" in metadata_lighting_dict else {}
                metadata_lighting_file.write(
                    "    "
                    + """
    actions:
      - action: light.turn_on
        data_template:
          color_temp: {}
          brightness_pct: {}
          entity_id: light.{}
      - delay: {}
      - action: input_boolean.turn_off
        entity_id: input_boolean.lighting_reset_adaptive_lighting_{}
                """.format(
                        device_config.get("color_temp_startup", 366),
                        int(device_config["hue_power_on_brightness"] / 254 * 100) if "hue_power_on_brightness" in device_config else 100,
                        metadata_lighting_dict["unique_id"],
                        reset_double_trigger_timeout,
                        metadata_lighting_dict["unique_id"],
                    ).strip()
                    + "\n"
                )
        metadata_lighting_file.write(
            "  "
            + """
  #####################################################################################
        """.strip()
            + "\n"
        )
    print(f"Build generate script [homeassistant] entity lighting persisted to [{metadata_lighting_path}]")

    # Diagnostics YAML
    metadata_diagnostic_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["entity_domain"] == "Zigbee Link Quality")
        & (metadata_hass_df["entity_group"] == "Diagnostics")
    ]
    metadata_diagnostic_dicts = [row.dropna().to_dict() for index, row in metadata_diagnostic_df.iterrows()]
    metadata_diagnostic_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/diagnostics.yaml"))
    with open(metadata_diagnostic_path, "w") as metadata_diagnostic_file:
        metadata_diagnostic_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
compensation:
  #####################################################################################
  weatherstation_console_battery_percent:
    unique_id: weatherstation_console_battery_percent
    source: sensor.weatherstation_console_battery_voltage
    unit_of_measurement: "%"
    degree: 3
    precision: 0
    lower_limit: true
    upper_limit: true
    data_points:
      - [ 4, 100 ]
      - [ 3.97, 99 ]
      - [ 3.95, 98 ]
      - [ 3.92, 96 ]
      - [ 3.91, 94 ]
      - [ 3.9, 93 ]
      - [ 3.89, 91 ]
      - [ 3.88, 88 ]
      - [ 3.87, 87 ]
      - [ 3.85, 83 ]
      - [ 3.83, 81 ]
      - [ 3.81, 65 ]
      - [ 3.79, 59 ]
      - [ 3.78, 56 ]
      - [ 3.76, 50 ]
      - [ 3.75, 49 ]
      - [ 3.74, 43 ]
      - [ 3.72, 38 ]
      - [ 3.7, 35 ]
      - [ 3.68, 33 ]
      - [ 3.66, 28 ]
      - [ 3.64, 22 ]
      - [ 3.62, 21 ]
      - [ 3.61, 18 ]
      - [ 3.59, 16 ]
      - [ 3.58, 15 ]
      - [ 3.56, 10 ]
      - [ 3.54, 9 ]
      - [ 3.52, 8 ]
      - [ 3.49, 7 ]
      - [ 3.48, 6 ]
      - [ 3.46, 5 ]
      - [ 3.44, 3 ]
      - [ 3.4, 2 ]
      - [ 3.38, 1 ]
      - [ 3.32, 0 ]
#######################################################################################
template:
  #####################################################################################
  - sensor:
      #################################################################################
      - unique_id: weatherstation_console_battery_capacity_pct
        default_entity_id: sensor.template_weatherstation_console_battery_capacity_pct
        device_class: battery
        state_class: measurement
        unit_of_measurement: "%"
        state: >-
          {{ states('sensor.compensation_sensor_weatherstation_console_battery_voltage') | int(None) }}
      #################################################################################
      - unique_id: weatherstation_coms_signal_quality_percentage
        default_entity_id: sensor.template_weatherstation_coms_signal_quality_percentage
        device_class: signal_strength
        state_class: measurement
        unit_of_measurement: "%"
        state: >-
          {{ states('sensor.weatherstation_coms_signal_quality') | int(0) }}
        """.strip()
            + "\n"
        )
        metadata_diagnostic_file.write(
            "      "
            + """
#######################################################################################
        """.strip()
            + "\n"
        )

        # Electricity YAML
        metadata_electricity_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0)
            & (metadata_hass_df["entity_status"] == "Enabled")
            & (metadata_hass_df["device_via_device"] == "Powercalc Proxy")
            & (metadata_hass_df["entity_namespace"].str.len() > 0)
            & (metadata_hass_df["unique_id"].str.len() > 0)
            & (metadata_hass_df["powercalc_enable"] == "True")
        ]
        metadata_electricity_proxy_dicts = [row.to_dict() for index, row in metadata_electricity_df.iterrows()]
        metadata_electricity_df = metadata_hass_df[
            (metadata_hass_df["index"] > 0)
            & (metadata_hass_df["entity_status"] == "Enabled")
            & (metadata_hass_df["entity_namespace"].str.len() > 0)
            & (metadata_hass_df["unique_id"].str.len() > 0)
            & (metadata_hass_df["powercalc_enable"] == "True")
        ]
        metadata_electricity_dicts = {}
        metadata_electricity_ungrouped_dicts = []
        metadata_electricity_single_group_dicts = {}
        for electricity_dict in [row.dropna().to_dict() for index, row in metadata_electricity_df.iterrows()]:
            if "powercalc_group_4" in electricity_dict:
                dict_group4 = electricity_dict["powercalc_group_4"]
                if "powercalc_group_1" in electricity_dict and "powercalc_group_2" in electricity_dict and "powercalc_group_3" in electricity_dict:
                    dict_group1 = electricity_dict["powercalc_group_1"]
                    dict_group2 = electricity_dict["powercalc_group_2"]
                    dict_group3 = electricity_dict["powercalc_group_3"]
                    if dict_group1 not in metadata_electricity_dicts:
                        metadata_electricity_dicts[dict_group1] = {}
                    if dict_group2 not in metadata_electricity_dicts[dict_group1]:
                        metadata_electricity_dicts[dict_group1][dict_group2] = {}
                    if dict_group3 not in metadata_electricity_dicts[dict_group1][dict_group2]:
                        metadata_electricity_dicts[dict_group1][dict_group2][dict_group3] = {}
                    if dict_group4 not in metadata_electricity_dicts[dict_group1][dict_group2][dict_group3]:
                        metadata_electricity_dicts[dict_group1][dict_group2][dict_group3][dict_group4] = []
                    metadata_electricity_dicts[dict_group1][dict_group2][dict_group3][dict_group4].append(electricity_dict)
                else:
                    if dict_group4 not in metadata_electricity_single_group_dicts:
                        metadata_electricity_single_group_dicts[dict_group4] = []
                    metadata_electricity_single_group_dicts[dict_group4].append(electricity_dict)
            else:
                metadata_electricity_ungrouped_dicts.append(electricity_dict)
        metadata_electricity_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/electricity.yaml"))
        with open(metadata_electricity_path, "w") as metadata_electricity_file:
            metadata_electricity_file.write(
                """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
powercalc:
  group_power_update_interval: 5
  energy_update_interval: 5
  power_sensor_precision: 1
  energy_sensor_precision: 3
  power_sensor_naming: '{} Power'
  energy_sensor_naming: '{} Energy'
  create_utility_meters: true
  discovery:
    enabled: false  
  utility_meter_types:
    - daily
    - weekly
    - monthly
    - yearly
  #####################################################################################
  sensors:
            """.strip()
                + "\n"
            )
            for electricity_dict in metadata_electricity_ungrouped_dicts:
                dict_config = ("\n      " + electricity_dict["powercalc_config"].replace("\n", "\n      ")) if "powercalc_config" in electricity_dict else ""
                metadata_electricity_file.write(
                    "    "
                    + """
    ###################################################################################
    - entity_id: {}.{}{}
                """.format(
                        electricity_dict["entity_namespace"],
                        electricity_dict["unique_id"],
                        dict_config,
                    ).strip()
                    + "\n"
                )
            for dict_group1 in metadata_electricity_single_group_dicts:
                metadata_electricity_file.write(
                    "    "
                    + f"""
    ###################################################################################
    - create_group: {dict_group1}
      entities:
                """.strip()
                    + "\n"
                )
                for electricity_dict in metadata_electricity_single_group_dicts[dict_group1]:
                    dict_config = ("\n          " + electricity_dict["powercalc_config"].replace("\n", "\n          ")) if "powercalc_config" in electricity_dict else ""
                    metadata_electricity_file.write(
                        "        "
                        + """
        - entity_id: {}.{}{}
                    """.format(
                            electricity_dict["entity_namespace"],
                            electricity_dict["unique_id"],
                            dict_config,
                        ).strip()
                        + "\n"
                    )
            for dict_group1 in metadata_electricity_dicts:
                metadata_electricity_file.write(
                    "    "
                    + f"""
    ###################################################################################
    - create_group: {dict_group1}
      entities:
                """.strip()
                    + "\n"
                )
                for dict_group2 in metadata_electricity_dicts[dict_group1]:
                    metadata_electricity_file.write(
                        "        "
                        + f"""
        ###############################################################################
        - create_group: {dict_group2}
          entities:
                    """.strip()
                        + "\n"
                    )
                    for dict_group3 in metadata_electricity_dicts[dict_group1][dict_group2]:
                        metadata_electricity_file.write(
                            "            "
                            + f"""
            ###########################################################################
            - create_group: {dict_group3}
              entities:
                        """.strip()
                            + "\n"
                        )
                        for dict_group4 in metadata_electricity_dicts[dict_group1][dict_group2][dict_group3]:
                            metadata_electricity_file.write(
                                "                "
                                + f"""
                #######################################################################
                - create_group: {dict_group4}
                  entities:
                            """.strip()
                                + "\n"
                            )
                            for electricity_dict in metadata_electricity_dicts[dict_group1][dict_group2][dict_group3][dict_group4]:
                                dict_config = (
                                    ("\n                      " + electricity_dict["powercalc_config"].replace("\n", "\n                      ")) if "powercalc_config" in electricity_dict else ""
                                )
                                metadata_electricity_file.write(
                                    "                    "
                                    + """
                    - entity_id: {}.{}{}{}
                              """.format(
                                        electricity_dict["entity_namespace"],
                                        electricity_dict["unique_id"],
                                        dict_config,
                                        "\n                      manufacturer: {}\n".format(electricity_dict["manufacturer_alias"]) if "manufacturer_alias" in electricity_dict else "",
                                    ).strip()
                                    + "\n"
                                )
            metadata_electricity_file.write(
                "  "
                + """
  #####################################################################################
            """.strip()
                + "\n"
            )
            metadata_electricity_file.write(
                """
template:
  #####################################################################################
  - binary_sensor:
            """.strip()
                + "\n"
            )
            for metadata_electricity_proxy_dict in metadata_electricity_proxy_dicts:
                metadata_electricity_proxy_type = (
                    metadata_electricity_proxy_dict["device_proxy_type"]
                    if (
                        "device_proxy_type" in metadata_electricity_proxy_dict
                        and str(metadata_electricity_proxy_dict["device_proxy_type"]) != ""
                        and str(metadata_electricity_proxy_dict["device_proxy_type"]) != "nan"
                        and str(metadata_electricity_proxy_dict["device_proxy_type"]) != "none"
                    )
                    else "switch"
                )
                metadata_electricity_proxy_state = (
                    "states('media_player.{}') != \"unavailable\"".format(
                        metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                    )
                    if (metadata_electricity_proxy_type == "media_player" and "device_model" in metadata_electricity_proxy_dict and metadata_electricity_proxy_dict["device_model"] == "Move")
                    else (
                        "states('{}.{}')".format(
                            metadata_electricity_proxy_type,
                            metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                        )
                    )
                )
                metadata_electricity_file.write(
                    "      "
                    + """
      #################################################################################
      - unique_id: {}
        default_entity_id: binary_sensor.{}
        state: >-
          {{{{ {} }}}}
                """.format(
                        metadata_electricity_proxy_dict["unique_id"].replace("template_", ""),
                        metadata_electricity_proxy_dict["unique_id"],
                        metadata_electricity_proxy_state,
                    ).strip()
                    + "\n"
                )
                if "device_model" in metadata_electricity_proxy_dict and metadata_electricity_proxy_dict["device_model"] == "STARKVIND":
                    metadata_electricity_file.write(
                        "        "
                        + """
        attributes:
          fan_speed: >-
            {{{{ states('sensor.{}_fan_speed') | int(0) }}}}
                    """.format(
                            metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                        ).strip()
                        + "\n"
                    )
                if "device_model" in metadata_electricity_proxy_dict and metadata_electricity_proxy_dict["device_model"] == "Move":
                    metadata_electricity_file.write(
                        "        "
                        + """
        attributes:
          charging_state: >-
            {{%- if states('binary_sensor.{}_power') == "on" and states('sensor.{}_battery') | int(0) < 100 -%}}
              {{{{ 100 - (states('sensor.{}_battery') | int(0)) }}}}
            {{% else %}}
              {{{{ 0 }}}}
            {{% endif %}}
                    """.format(
                            metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                            metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                            metadata_electricity_proxy_dict["unique_id"].replace("template_", "").replace("_proxy", ""),
                        ).strip()
                        + "\n"
                    )
            metadata_electricity_file.write(
                "      "
                + """
      #################################################################################
            """.strip()
                + "\n"
            )

    # Build action YAML
    metadata_action_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["device_via_device"] == "Action")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["friendly_name"].str.len() > 0)
        & (metadata_hass_df["linked_entity"].str.len() > 0)
        & (metadata_hass_df["linked_service"].str.len() > 0)
        & (metadata_hass_df["icon"].str.len() > 0)
    ]
    metadata_action_dicts = [row.dropna().to_dict() for index, row in metadata_action_df.iterrows()]
    metadata_action_path = abspath(join(DIR_ROOT, "src/main/resources/data/custom_packages/scripts.yaml"))
    with open(metadata_action_path, "w") as metadata_action_file:
        metadata_action_file.write(
            """
#######################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
#######################################################################################
script:
        """.strip()
            + "\n"
        )
        metadata_action_file.writelines(
            "  "
            + """
  #####################################################################################
  {}:
    alias: "{}"
    description: "{}"
    icon: {}
    mode: queued
    sequence:
      - action: {}
        target:
          entity_id: {}
              """.format(
                metadata_action_dict["unique_id"],
                metadata_action_dict["friendly_name"],
                metadata_action_dict["friendly_name"],
                metadata_action_dict["icon"],
                metadata_action_dict["linked_service"],
                metadata_action_dict["linked_entity"],
            ).strip()
            + "\n"
            for metadata_action_dict in metadata_action_dicts
        )

    # Build lovelace YAML
    metadata_lovelace_df = metadata_hass_df[
        (metadata_hass_df["index"] > 0)
        & (metadata_hass_df["entity_status"] == "Enabled")
        & (metadata_hass_df["entity_namespace"].str.len() > 0)
        & (metadata_hass_df["unique_id"].str.len() > 0)
        & (metadata_hass_df["friendly_name"].str.len() > 0)
        & (metadata_hass_df["entity_domain"].str.len() > 0)
        & (metadata_hass_df["entity_group"].str.len() > 0)
        & (metadata_hass_df["hass_display_mode"].str.len() > 0)
    ]
    metadata_lovelace_dicts = [row.dropna().to_dict() for index, row in metadata_lovelace_df.iterrows()]
    metadata_lovelace_group_domain_dicts = OrderedDict()
    for metadata_lovelace_dict in metadata_lovelace_dicts:
        group = metadata_lovelace_dict["entity_group"]
        domain = metadata_lovelace_dict["entity_domain"]
        if group not in metadata_lovelace_group_domain_dicts:
            metadata_lovelace_group_domain_dicts[group] = OrderedDict()
        if domain not in metadata_lovelace_group_domain_dicts[group]:
            metadata_lovelace_group_domain_dicts[group][domain] = []
        metadata_lovelace_group_domain_dicts[group][domain].append(metadata_lovelace_dict)
    for group in metadata_lovelace_group_domain_dicts:
        metadata_lovelace_path = abspath(join(DIR_ROOT, "src/main/resources/data/ui-lovelace", group.lower() + ".yaml"))
        with open(metadata_lovelace_path, "w") as metadata_lovelace_file:
            metadata_lovelace_file.write(
                """
################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!            
            """.strip()
                + "\n"
            )
            for domain in metadata_lovelace_group_domain_dicts[group]:
                metadata_lovelace_graph_dicts = [
                    metadata_lovelace_dict for metadata_lovelace_dict in metadata_lovelace_group_domain_dicts[group][domain] if metadata_lovelace_dict["hass_display_mode"] == "Graph"
                ]
                if metadata_lovelace_graph_dicts:
                    metadata_lovelace_file.write(
                        """
################################################################################
- type: custom:mini-graph-card
  name: {}{}
  font_size_header: 19
  aggregate_func: max
  hours_to_show: 48
  points_per_hour: 6
  line_width: 2
  tap_action: none
  show_state: true
  show_indicator: true
  show:
    loading_indicator: false
    extrema: true
    fill: false
  entities:
                    """.format(domain, ("\n  icon: " + metadata_lovelace_graph_dicts[0]["icon"]) if "icon" in metadata_lovelace_graph_dicts[0] else "").strip()
                        + "\n"
                    )
                    metadata_lovelace_file.writelines(
                        "    "
                        + (
                            """
    - entity: {}.{}
      name: {}
                        """.format(
                                metadata_lovelace_graph_dict["entity_namespace"],
                                metadata_lovelace_graph_dict["unique_id"],
                                metadata_lovelace_graph_dict["friendly_name"],
                            )
                        ).strip()
                        + "\n"
                        for metadata_lovelace_graph_dict in metadata_lovelace_graph_dicts
                    )
                if metadata_lovelace_group_domain_dicts[group][domain]:
                    metadata_lovelace_first_display_mode = None
                    metadata_lovelace_first_display_type = "entities"
                    for metadata_lovelace_dict in metadata_lovelace_group_domain_dicts[group][domain]:
                        metadata_lovelace_current_display_mode = metadata_lovelace_dict["hass_display_mode"].split("_")[0]
                        if metadata_lovelace_current_display_mode != metadata_lovelace_first_display_mode:
                            metadata_lovelace_first_display_mode = metadata_lovelace_current_display_mode
                            metadata_lovelace_first_dict = metadata_lovelace_dict
                            metadata_lovelace_first_display_type = metadata_lovelace_first_dict.get("hass_display_type", "entities")
                            if metadata_lovelace_first_display_type == "entities":
                                metadata_lovelace_file.write(
                                    """
################################################################################
- type: entities
                                """.strip()
                                    + "\n"
                                )
                                if not metadata_lovelace_graph_dicts:
                                    metadata_lovelace_file.write(
                                        "  "
                                        + f"""
  title: {domain}
                                    """.strip()
                                        + "\n"
                                    )
                                    if "NoToggle" in metadata_lovelace_first_dict["hass_display_mode"]:
                                        metadata_lovelace_file.write(
                                            "  "
                                            + """
  show_header_toggle: false
                                        """.strip()
                                            + "\n"
                                        )
                                metadata_lovelace_file.write(
                                    "  "
                                    + """
  entities:
                                """.strip()
                                    + "\n"
                                )
                        if "hass_display_type" not in metadata_lovelace_dict or metadata_lovelace_dict["hass_display_type"] == "entities":
                            metadata_lovelace_file.write(
                                "    "
                                + (
                                    """
    - entity: {}.{}
      name: {}
                            """.format(
                                        metadata_lovelace_dict["entity_namespace"],
                                        metadata_lovelace_dict["unique_id"],
                                        metadata_lovelace_dict["friendly_name"],
                                    )
                                ).strip()
                                + "\n"
                            )
                            if "icon" in metadata_lovelace_dict:
                                metadata_lovelace_file.write(
                                    "      "
                                    + """
      icon: {}
                                """.format(
                                        metadata_lovelace_dict["icon"],
                                    ).strip()
                                    + "\n"
                                )
                        elif metadata_lovelace_dict["hass_display_mode"] != "Break":
                            metadata_lovelace_file.write(
                                """
################################################################################
- type: {}
  entity: {}.{}
                            """.format(
                                    metadata_lovelace_first_display_type,
                                    metadata_lovelace_dict["entity_namespace"],
                                    metadata_lovelace_dict["unique_id"],
                                ).strip()
                                + "\n"
                            )
                            if metadata_lovelace_first_display_type == "picture-entity":
                                metadata_lovelace_file.write(
                                    "  "
                                    + """
  show_name: false
  show_state: false
  camera_view: live
                                """.strip()
                                    + "\n"
                                )
                        else:
                            metadata_lovelace_file.write(
                                f"""
################################################################################
- type: {metadata_lovelace_first_display_type}
                            """.strip()
                                + "\n"
                            )
            metadata_lovelace_file.write(
                """
################################################################################
            """.strip()
                + "\n"
            )
            print(f"Build generate script [homeassistant] entity group [{group.lower()}] persisted to lovelace [{metadata_lovelace_path}]")

    # Verify template entity IDs
    class TemplateLoader(yaml.SafeLoader):
        pass

    TemplateLoader.add_multi_constructor("!", lambda loader, suffix, node: None)
    template_entity_ids = set()
    for template_package_path in sorted(glob.glob(join(DIR_ROOT, "src/main/resources/data/custom_packages/*.yaml"))):
        with open(template_package_path) as template_package_file:
            template_package = yaml.load(template_package_file, Loader=TemplateLoader) or {}
        for template_block in template_package.get("template", []):
            for template_domain, template_entities in template_block.items():
                if template_domain in ("triggers", "trigger", "conditions", "condition", "actions", "action") or not isinstance(template_entities, list):
                    continue
                for template_entity in template_entities:
                    template_entity_id = "{}.template_{}".format(template_domain, template_entity.get("unique_id"))
                    if template_entity.get("default_entity_id") != template_entity_id:
                        raise ValueError(
                            "Build generate script [homeassistant] template entity [{}] in [{}] declares default_entity_id [{}] expected [{}]".format(
                                template_entity.get("unique_id"), basename(template_package_path), template_entity.get("default_entity_id"), template_entity_id
                            )
                        )
                    template_entity_ids.add(template_entity_id)
    template_rows = {
        "{}.{}".format(row["entity_namespace"], row["unique_id"])
        for _, row in metadata_hass_df[(metadata_hass_df["index"] > 0) & (metadata_hass_df["entity_status"] == "Enabled") & (metadata_hass_df["unique_id"].str.startswith("template_"))].iterrows()
    }
    template_unwritten = sorted(template_rows - template_entity_ids)
    if template_unwritten:
        raise ValueError("Build generate script [homeassistant] template entities [{}] are enabled in the entity metadata but no package writes them".format(",".join(template_unwritten)))
    print(f"Build generate script [homeassistant] template entity ids verified [{len(template_entity_ids)}]")
