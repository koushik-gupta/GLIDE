# Data Model: UI Components & IPC

### Hand Tracking Payload (IPC)
- `isActive`: boolean
- `fps`: number
- `confidence`: number (0-100)
- `landmarks`: Array of {x, y, z} coordinates

### System Telemetry (IPC)
- `cpu`: number (percentage)
- `memory`: string (e.g., "1.2 GB / 6 GB")
- `latency`: number (ms)
- `fps`: number

### Module Status
- `camera`: "Connected" | "Disconnected" | "Error"
- `handTracking`: "Active" | "Inactive" | "Error"
- `cursorControl`: "Running" | "Stopped"
- `mediaControl`: "Ready" | "Unavailable"

### Configuration State
- `activeProfile`: string
- `cursorSensitivity`: number (e.g., 1.0)
- `volume`: number (0-100)
- `brightness`: number (0-100)
