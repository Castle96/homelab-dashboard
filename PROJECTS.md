# Observatory Projects

A short list of projects that fit the astrophysics homelab and reuse hardware
and code already in `~/Projects`.

## 1. Pulsar — Observatory Sensor Hub

- **Base:** `esp32_sensor_hub` (ESP32 C3, DHT11, HC-SR04, MPU6050, TTP223).
- **Goal:** mount the sensor node at the telescope/rack, publish temperature,
  humidity and motion over MQTT to Helios (Home Assistant).
- **Runs on:** ESP32 + homeassistant. No new server load.
- **First step:** point the firmware MQTT broker at homeassistant and add an
  MQTT device in Home Assistant.

## 2. Deep Field — Astrophotography Pipeline

- **Base:** Odette (HolyArrs/Immich slot) + Borant storage.
- **Goal:** ingest telescope frames, stack them, and publish finished images.
- **Stack:** Stellarium Web (browser planetarium), Siril or Seestar workflow
  for stacking, Immich for the finished gallery.
- **First step:** deploy Immich on Odette to replace the dead `svc:immich`
  endpoint, then add a Stellarium Web container on Boötes Lab.

## 3. Parallax — Local Astronomy Assistant

- **Base:** `local-model` (Gemma GGUF + llama.cpp) on mordecai.
- **Goal:** offline Q&A over a star catalogue, observing logs and sensor data.
- **Stack:** `uv run lmctl dev rag-demo` with star-catalogue text files.
- **First step:** add a small star-catalogue document set to `data/docs` and
  run the existing RAG demo.

## 4. Orbital Forge — Rack and Mount Parts

- **Base:** `rack-enclosure` (STL/3MF generators) + OctoPrint on Borant.
- **Goal:** print brackets for the sensor hub, camera and cable routing.
- **First step:** export the rack STLs and add an OctoPrint job for one mount.
