/*
 * Watch Approve configuration.
 *
 * RELAY_URL: for desktop testing, http://127.0.0.1:8787 works because the
 * browser and relay run on the same laptop. On the Galaxy Watch, 127.0.0.1
 * means the watch itself: replace it with your laptop's LAN IP, for example
 * "http://192.168.1.23:8787" (same port as bind_port in config.json).
 *
 * TOKEN: must exactly match "token" in config.json, and must be changed in
 * both places from the placeholder before real use.
 */
const RELAY_URL = "http://127.0.0.1:8787";
const TOKEN = "CHANGE-ME-long-random-string";
