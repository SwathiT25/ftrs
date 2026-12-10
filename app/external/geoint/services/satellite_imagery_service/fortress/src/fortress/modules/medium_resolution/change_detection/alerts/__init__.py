"""Fortress alerts: mirrors the Fortress operations store's alerts into GeoInt's alert list and builds the change ZIP attached to an alert.
The generic alert engine (list, read state, e-mail, the scan loop) stays in GeoInt and calls these two through `geoint.sdk.monitoring`."""
