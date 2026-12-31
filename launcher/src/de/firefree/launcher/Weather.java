package de.firefree.launcher;

import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

/** Open-Meteo (no key). Blocking: call off the main thread. Own connection: nothing here talks to the Jellyfin server. */
final class Weather {
    static String get(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(4000);
        c.setReadTimeout(6000);
        c.setRequestProperty("User-Agent", "FireTV-Launcher");
        if (c.getResponseCode() >= 300) throw new Exception("HTTP " + c.getResponseCode());
        try (java.io.InputStream in = c.getInputStream()) { return new String(Jf.readAll(in), StandardCharsets.UTF_8); }
    }

    /** City name to {name, lat, lon}, or null if unknown. */
    static String[] find(String city) throws Exception {
        JSONArray a = new JSONObject(get("https://geocoding-api.open-meteo.com/v1/search?count=1&language=de&name=" + URLEncoder.encode(city, "UTF-8"))).optJSONArray("results");
        if (a == null || a.length() == 0) return null;
        JSONObject r = a.getJSONObject(0);
        return new String[] {r.optString("name"), String.valueOf(r.optDouble("latitude")), String.valueOf(r.optDouble("longitude"))};
    }

    /** {"12°", wmo code, "1" day / "0" night, temperature, "15°" today's max, "4°" today's min, hours, days (both as Forecast reads them)} for the given place (one request). */
    static String[] now(String lat, String lon) throws Exception {
        JSONObject o = new JSONObject(get("https://api.open-meteo.com/v1/forecast?current=temperature_2m,weather_code,is_day"
                + "&hourly=weather_code,precipitation,precipitation_probability&daily=weather_code,temperature_2m_max,temperature_2m_min&timezone=auto&forecast_days=4&latitude=" + lat + "&longitude=" + lon));
        JSONObject c = o.getJSONObject("current"), d = o.optJSONObject("daily");
        double t = c.getDouble("temperature_2m");
        String max = "", min = "";
        if (d != null && d.optJSONArray("temperature_2m_max") != null && d.optJSONArray("temperature_2m_min") != null) {
            max = Math.round(d.getJSONArray("temperature_2m_max").optDouble(0, t)) + "°";
            min = Math.round(d.getJSONArray("temperature_2m_min").optDouble(0, t)) + "°";
        }
        return new String[] {Math.round(t) + "°", String.valueOf(c.getInt("weather_code")), String.valueOf(c.optInt("is_day", 1)), String.valueOf(t), max, min,
                table(o.optJSONObject("hourly"), "", "weather_code", "precipitation", "precipitation_probability"),
                table(d, "°", "weather_code", "temperature_2m_max", "temperature_2m_min")};
    }

    /** Open-Meteo's columns as "time|a|b|c" rows; unit: the last two are rounded and get it. A row with a gap is left out. */
    private static String table(JSONObject o, String unit, String... cols) {
        JSONArray time = o == null ? null : o.optJSONArray("time");
        StringBuilder out = new StringBuilder();
        rows:
        for (int i = 0; time != null && i < time.length(); i++) {
            StringBuilder row = new StringBuilder(time.optString(i));
            for (int k = 0; k < cols.length; k++) {
                double v = o.optJSONArray(cols[k]) == null ? Double.NaN : o.optJSONArray(cols[k]).optDouble(i);
                if (Double.isNaN(v)) continue rows;
                row.append('|').append(k > 0 && unit.isEmpty() ? String.valueOf(v) : String.valueOf(Math.round(v))).append(k > 0 ? unit : "");
            }
            out.append(row).append(' ');
        }
        return out.toString();
    }

    /** Server status page (optional, address from the build): {"Umwandlung 16 %", fraction 0..1 or -1, "638 Musikvideos · 225 Trailer"}. */
    static String[] status(String url) throws Exception {
        JSONObject o = new JSONObject(get(url));
        StringBuilder run = new StringBuilder();
        double frac = -1;
        JSONArray st = o.optJSONArray("stufen");
        for (int i = 0; st != null && i < st.length(); i++) {
            JSONObject s = st.getJSONObject(i);
            if (!"läuft".equals(s.optString("status"))) continue;
            if (run.length() > 0) run.append(" · ");
            run.append(s.optString("name"));
            if (!s.isNull("prozent")) {
                double p = s.optDouble("prozent", 0);
                run.append(' ').append(Math.round(p)).append(" %");
                if (frac < 0) frac = p / 100;
            }
        }
        java.util.List<JSONObject> done = new java.util.ArrayList<>();
        JSONArray z = o.optJSONArray("zaehler");
        for (int i = 0; z != null && i < z.length(); i++) if (z.getJSONObject(i).optDouble("gesamt", 0) >= 1) done.add(z.getJSONObject(i));
        java.util.Collections.sort(done, (a, b) -> Double.compare(b.optDouble("gesamt"), a.optDouble("gesamt")));
        StringBuilder sum = new StringBuilder();
        for (int i = 0; i < Math.min(3, done.size()); i++) {
            JSONObject c = done.get(i);
            if (sum.length() > 0) sum.append(" · ");
            String gb = c.optString("key").equals("gb") ? " GB" : "";
            sum.append(String.format(java.util.Locale.GERMANY, "%,d", Math.round(c.optDouble("gesamt")))).append(gb).append(' ').append(shortLabel(c));
        }
        return new String[] {run.toString(), String.valueOf(frac), sum.toString()};
    }

    private static String shortLabel(JSONObject c) {
        switch (c.optString("key")) {
            case "trailers": return "Trailer";
            case "themes": return "Titelmusiken";
            case "videos": return "Musikvideos";
            case "videos4k": return "4K-Videos";
            case "tracks": return "Lieder repariert";
            case "gb": return "gespart";
            default: return c.optString("label");
        }
    }

    private static final double[] STOP_T = {0, 10, 18, 25, 30};
    private static final int[] STOP_C = {0xFF8FB8E8, 0xFF86C2CC, 0xFFE6E6EA, 0xFFE6B86A, 0xFFE8895F}; // icy, cool, neutral, warm, hot: muted

    /** Soft colour for a temperature in degrees C, interpolated between the stops. */
    static int tint(double t) {
        if (t <= STOP_T[0]) return STOP_C[0];
        for (int i = 1; i < STOP_T.length; i++) if (t <= STOP_T[i]) {
            float f = (float) ((t - STOP_T[i - 1]) / (STOP_T[i] - STOP_T[i - 1]));
            int a = STOP_C[i - 1], b = STOP_C[i], o = 0xFF000000;
            for (int s = 16; s >= 0; s -= 8) o |= Math.round(((a >> s) & 255) * (1 - f) + ((b >> s) & 255) * f) << s;
            return o;
        }
        return STOP_C[STOP_C.length - 1];
    }

    static String word(int c) {
        if (c == 0) return "Klar";
        if (c <= 2) return "Heiter";
        if (c == 3) return "Bedeckt";
        if (c == 45 || c == 48) return "Nebel";
        if (c >= 51 && c <= 57) return "Nieselregen";
        if ((c >= 61 && c <= 67) || (c >= 80 && c <= 82)) return "Regen";
        if ((c >= 71 && c <= 77) || c == 85 || c == 86) return "Schnee";
        return c >= 95 ? "Gewitter" : "Wolken";
    }
}
