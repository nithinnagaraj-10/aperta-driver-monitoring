# Vehicle integration (hazard lights, controlled slowdown)

**Status: interface only. Nothing is connected and nothing is simulated.**

Aperta runs on a laptop with a webcam. `vehicle.py` defines the interface
a real vehicle integration would implement, and the default
`NoVehicleAdapter` reports every capability as *Not available*. When the
emergency workflow escalates it calls `on_driver_unresponsive()` and logs the
adapter's honest answer ("not performed - no vehicle interface connected").

## Why this is not done from an application

| Action | What it really requires |
|---|---|
| Hazard lights | Access to the body-control module through the manufacturer's gateway. Most modern vehicles have a secure gateway that blocks unauthenticated CAN writes, by design. |
| Controlled slowdown / stop in lane | An ADAS function ("emergency stop assist", UNECE R79 / R157-type behaviour) with redundant sensing, steering and braking control, developed and validated to **ISO 26262** (functional safety) and **ISO 21448** (SOTIF). Some production vehicles already ship this for unresponsive drivers. |

Injecting raw CAN frames from a laptop to brake or steer a moving car is
dangerous, can defeat other safety systems, and is illegal on public roads in
most jurisdictions. This project deliberately does not do it.

## How an approved integration would plug in

```python
class OemGatewayAdapter(VehicleAdapter):
    name = "oem-gateway"

    def capabilities(self):
        # Ask the certified gateway what it allows for this vehicle.
        ...

    def activate_hazard_lights(self):
        # Request via the manufacturer's authenticated API; return what actually happened.
        ...

    def request_controlled_slowdown(self):
        # Hand over to the vehicle's own certified emergency-stop function.
        # The vehicle - not Aperta - decides whether and how to act.
        ...
```

Then pass it to `EmergencyManager(..., vehicle=OemGatewayAdapter())` in
`engine.py`. Requirements for any real adapter:

1. Report only what was actually performed (never `performed=True` on a guess).
2. Aperta only *requests*; the vehicle's certified function owns the decision.
3. Require a second, independent confirmation of driver state (e.g. steering
   torque / hands-off detection) before any motion-related request.

## Safe, read-only options that *are* realistic

* **Vehicle speed** from the browser's GPS (already implemented, shown on the
  Drive tab and included in emergency alerts).
* **OBD-II read-only** (ELM327 adapter + `python-OBD`) for speed/RPM to adapt
  alert sensitivity when parked vs. moving - a good next feature.
