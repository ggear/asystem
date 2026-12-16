################################################################################
# WARNING: This file is written by the build process, any manual edits will be lost!
################################################################################

# sensor__battery [Home Assistant sensor__battery]
#   cadence <on-change>
#   tag module [always 'homeassistant']
#   tag entity_id* [Home Assistant entity_id:
#     back_door_lock_battery,
#     back_door_sensor_battery,
#     edwin_tanlet_battery_level,
#     front_door_lock_battery,
#     ipad_graham_battery_level,
#     iphone_graham_battery_level,
#     iphone_graham_watch_battery,
#     janes_ipad_battery_level,
#     janes_iphone_battery_level,
#     janes_iphone_battery_level_2,
#     janes_iphone_watch_battery_level,
#     kitchen_deck_battery,
#     kitchen_move_battery,
#     mlserver_weatherstation_console_battery_capacity_pct,
#     office_basement_battery,
#     office_dining_battery,
#     office_lounge_battery,
#     office_pantry_battery,
#     parents_move_battery,
#     pixel_tablet_battery_level,
#     pixel_tablet_battery_level_2,
#     rackmains_battery_charge_pct,
#     tablet_ada_battery_level,
#     tablet_ada_battery_level_2,
#     tablet_edwin_battery_level_2,
#     template_back_door_sensor_battery_last,
#     template_front_door_sensor_battery_last,
#     template_weatherstation_console_battery_capacity_pct,
#     template_weatherstation_console_battery_percent_int]
#   tag model_version [Home Assistant model_version:
#     10.200.2005,
#     10.200.2012,
#     10.200.2025,
#     10.200.2027]
#   tag unit_of_measurement [Home Assistant unit_of_measurement:
#     %]
#   field value - <on-change> [Home Assistant value]

sensor__battery,
  module=homeassistant,
  entity_id=<string>,
  model_version=<string>,
  unit_of_measurement=%
    value=<float>
  <timestamp>
