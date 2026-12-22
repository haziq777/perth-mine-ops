"""Settings shared by the services. Everything here is synthetic demo configuration."""
OPS_PORT = 8090
ERP_PORT = 8091
ERP_API_KEY = "demo-erp-key"      # shared secret between the integration layer and the ERP

IDLE_MINUTES = 3                  # continuous idling that raises EXCESS_IDLE
TEMP_HYSTERESIS_C = 5             # temperature must fall this far below the limit to clear the alert
FUEL_RECOVER_MARGIN_PCT = 10      # fuel must rise this far above the low-fuel level to clear the alert
OFFLINE_AFTER_S = 60              # no reading for this long => equipment shown as offline
MAX_FUTURE_S = 300                # readings stamped further ahead than this are rejected
MAX_AGE_DAYS = 30                 # readings older than this are rejected
OUTBOX_RETRY_S = 5                # how often failed ERP calls are retried
