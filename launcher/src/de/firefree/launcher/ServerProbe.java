package de.firefree.launcher;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Checks a typed server address without touching the active server and without any token: plain header, redirects only by hand
 * and only inside the same host (http to https behind a proxy). Pure Java, self-test with a local HttpServer.
 */
final class ServerProbe {
    static final String TAIL = "/System/Info/Public";

    /** "host:port" or a full address -> "http(s)://host[:port][/path]" without trailing slashes. */
    static String normalize(String url) {
        String u = url.trim();
        if (!u.matches("(?i)^https?://.*")) u = "http://" + u;
        while (u.endsWith("/")) u = u.substring(0, u.length() - 1);
        return u;
    }

    /** Returns the address to store (the final URL minus the probe path, so a proxy sub-path survives) or throws. */
    static String probe(String candidate) throws Exception {
        String url = normalize(candidate) + TAIL;
        for (int hop = 0; hop < 3; hop++) {
            HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
            c.setInstanceFollowRedirects(false);
            c.setConnectTimeout(4000);
            c.setReadTimeout(6000);
            c.setRequestProperty("Authorization", "MediaBrowser Client=\"Fire Free\", Device=\"Fire TV\", Version=\"1.0\"");
            c.setRequestProperty("Accept", "application/json");
            int code = c.getResponseCode();
            if (code >= 300 && code < 400) {
                String loc = c.getHeaderField("Location");
                if (loc == null) throw new Exception("redirect without target");
                URL next = new URL(new URL(url), loc);
                if (!next.getHost().equalsIgnoreCase(new URL(url).getHost())) throw new Exception("redirect to another host");
                url = next.toString();
                continue;
            }
            if (code >= 300) throw new Exception("HTTP " + code);
            ByteArrayOutputStream bo = new ByteArrayOutputStream();
            try (InputStream in = c.getInputStream()) { byte[] b = new byte[4096]; for (int n; (n = in.read(b)) > 0 && bo.size() < 65536; ) bo.write(b, 0, n); }
            if (!new String(bo.toByteArray(), StandardCharsets.UTF_8).contains("\"Version\"")) throw new Exception("not jellyfin");
            return baseOf(url);
        }
        throw new Exception("too many redirects");
    }

    static String baseOf(String probeUrl) throws Exception {
        int q = probeUrl.indexOf('?');
        String u = q < 0 ? probeUrl : probeUrl.substring(0, q);
        if (!u.endsWith(TAIL)) throw new Exception("redirect leaves the server path");
        return u.substring(0, u.length() - TAIL.length());
    }

    // ---- self-test: java -ea de.firefree.launcher.ServerProbe
    public static void main(String[] a) throws Exception {
        com.sun.net.httpserver.HttpServer s = com.sun.net.httpserver.HttpServer.create(new java.net.InetSocketAddress("127.0.0.1", 0), 0);
        int port = s.getAddress().getPort();
        String[] seenAuth = {null};
        s.createContext("/jellyfin" + TAIL, x -> { seenAuth[0] = x.getRequestHeaders().getFirst("Authorization"); byte[] b = "{\"Version\":\"10.9\"}".getBytes(); x.sendResponseHeaders(200, b.length); x.getResponseBody().write(b); x.close(); });
        s.createContext(TAIL, x -> { byte[] b = "{\"Version\":\"10.9\"}".getBytes(); x.sendResponseHeaders(200, b.length); x.getResponseBody().write(b); x.close(); });
        s.createContext("/moved" + TAIL, x -> { x.getResponseHeaders().add("Location", "http://127.0.0.1:" + port + "/jellyfin" + TAIL); x.sendResponseHeaders(302, -1); x.close(); });
        s.createContext("/away" + TAIL, x -> { x.getResponseHeaders().add("Location", "http://localhost:" + port + TAIL); x.sendResponseHeaders(302, -1); x.close(); });
        s.createContext("/html" + TAIL, x -> { byte[] b = "<html>".getBytes(); x.sendResponseHeaders(200, b.length); x.getResponseBody().write(b); x.close(); });
        s.start();
        try {
            assert probe("127.0.0.1:" + port).equals("http://127.0.0.1:" + port);
            assert probe("http://127.0.0.1:" + port + "/jellyfin/").equals("http://127.0.0.1:" + port + "/jellyfin");
            assert seenAuth[0] != null && !seenAuth[0].contains("Token") : seenAuth[0];
            assert probe("127.0.0.1:" + port + "/moved").equals("http://127.0.0.1:" + port + "/jellyfin") : "same-host redirect keeps the sub-path";
            for (String bad : new String[] {"/away", "/html", "/nothing"}) {
                try { probe("127.0.0.1:" + port + bad); assert false : bad; } catch (Exception expected) {}
            }
            assert normalize(" Example.org:8096// ").equals("http://Example.org:8096");
        } finally { s.stop(0); }
        System.out.println("ServerProbe OK");
    }
}
