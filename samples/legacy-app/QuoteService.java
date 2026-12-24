import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;

import java.io.IOException;
import java.io.OutputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;

/**
 * Minimal Legacy Java Quote Service (zero external dependencies, runs with -Xmx256m).
 * Supports both HTTP server mode and CLI `--quote <amount> <tier>` for rust-anything recording.
 */
public class QuoteService {
    public static double discountRate(String tier) {
        if ("gold".equalsIgnoreCase(tier)) return 0.15;
        if ("silver".equalsIgnoreCase(tier)) return 0.10;
        return 0.0;
    }

    public static String quoteJson(double amount, String tier) {
        String normalized = tier == null ? "standard" : tier.toLowerCase();
        double discount = Math.round(amount * discountRate(normalized) * 100.0) / 100.0;
        double total = Math.round((amount - discount) * 100.0) / 100.0;
        return String.format(
            "{\"amount\":%.2f,\"tier\":\"%s\",\"discount\":%.2f,\"total\":%.2f,\"runtime\":\"java-jvm\"}",
            amount, normalized, discount, total
        );
    }

    private static Map<String, String> parseQuery(String query) {
        Map<String, String> params = new HashMap<>();
        if (query == null || query.isEmpty()) return params;
        for (String pair : query.split("&")) {
            String[] kv = pair.split("=", 2);
            if (kv.length == 2) params.put(kv[0], kv[1]);
        }
        return params;
    }

    private static void sendJson(HttpExchange exchange, int status, String json) throws IOException {
        byte[] bytes = json.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json");
        exchange.sendResponseHeaders(status, bytes.length);
        try (OutputStream os = exchange.getResponseBody()) {
            os.write(bytes);
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length >= 3 && "--quote".equals(args[0])) {
            double amount = Double.parseDouble(args[1]);
            System.out.println(quoteJson(amount, args[2]));
            return;
        }
        int port = Integer.parseInt(System.getenv().getOrDefault("PORT", "8080"));
        HttpServer server = HttpServer.create(new InetSocketAddress(port), 0);
        server.createContext("/health", ex -> sendJson(ex, 200, "{\"status\":\"ok\",\"runtime\":\"java-jvm\"}"));
        server.createContext("/api/v1/quote", ex -> {
            Map<String, String> q = parseQuery(ex.getRequestURI().getQuery());
            double amount = Double.parseDouble(q.getOrDefault("amount", "0"));
            if (amount < 0) {
                sendJson(ex, 400, "{\"error\":\"amount must be >= 0\"}");
                return;
            }
            sendJson(ex, 200, quoteJson(amount, q.getOrDefault("tier", "standard")));
        });
        server.start();
        System.out.println("legacy-quote-app (Java) listening on :" + port);
    }
}
