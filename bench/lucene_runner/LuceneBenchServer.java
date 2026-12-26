import java.io.BufferedInputStream;
import java.io.BufferedReader;
import java.io.DataInputStream;
import java.io.FileInputStream;
import java.io.InputStreamReader;
import java.io.PrintWriter;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

import org.apache.lucene.analysis.en.EnglishAnalyzer;
import org.apache.lucene.document.Document;
import org.apache.lucene.document.Field;
import org.apache.lucene.document.KnnFloatVectorField;
import org.apache.lucene.document.StoredField;
import org.apache.lucene.document.StringField;
import org.apache.lucene.document.TextField;
import org.apache.lucene.index.DirectoryReader;
import org.apache.lucene.index.IndexWriter;
import org.apache.lucene.index.IndexWriterConfig;
import org.apache.lucene.index.StoredFields;
import org.apache.lucene.index.Term;
import org.apache.lucene.index.VectorSimilarityFunction;
import org.apache.lucene.queryparser.classic.QueryParser;
import org.apache.lucene.search.IndexSearcher;
import org.apache.lucene.search.KnnFloatVectorQuery;
import org.apache.lucene.search.Query;
import org.apache.lucene.search.ScoreDoc;
import org.apache.lucene.search.TopDocs;
import org.apache.lucene.search.TopScoreDocCollectorManager;
import org.apache.lucene.search.similarities.BM25Similarity;
import org.apache.lucene.store.Directory;
import org.apache.lucene.store.MMapDirectory;

/**
 * Tuned Apache Lucene 10.1.0 benchmark server (MMapDirectory, EnglishAnalyzer,
 * forceMerge(1), Block-Max WAND via TopScoreDocCollectorManager, HNSW DOT_PRODUCT).
 * Protocol: line-oriented tab-separated commands on stdin, JSON line responses on stdout.
 */
public final class LuceneBenchServer {
    private static EnglishAnalyzer analyzer;
    private static Directory dir;
    private static DirectoryReader reader;
    private static IndexSearcher searcher;
    private static IndexWriter writer;
    private static float[][] qvecs;
    private static String[] qtexts;
    private static int dim = 0;

    private static float[][] loadFloat32Matrix(Path path, int expectedDim) throws Exception {
        try (DataInputStream in = new DataInputStream(new BufferedInputStream(new FileInputStream(path.toFile()), 1 << 20))) {
            int rows = Integer.reverseBytes(in.readInt());
            int cols = Integer.reverseBytes(in.readInt());
            if (expectedDim > 0 && cols != expectedDim) {
                throw new IllegalArgumentException("dim mismatch: " + cols + " vs " + expectedDim);
            }
            float[][] mat = new float[rows][cols];
            byte[] buf = new byte[cols * 4];
            for (int r = 0; r < rows; r++) {
                in.readFully(buf);
                float[] row = mat[r];
                for (int c = 0; c < cols; c++) {
                    int off = c * 4;
                    int bits = (buf[off] & 0xff)
                        | ((buf[off + 1] & 0xff) << 8)
                        | ((buf[off + 2] & 0xff) << 16)
                        | ((buf[off + 3] & 0xff) << 24);
                    row[c] = Float.intBitsToFloat(bits);
                }
            }
            return mat;
        }
    }

    private static List<String[]> loadTsv(Path path) throws Exception {
        List<String[]> out = new ArrayList<>();
        try (BufferedReader br = Files.newBufferedReader(path, StandardCharsets.UTF_8)) {
            String line;
            while ((line = br.readLine()) != null) {
                out.add(line.split("\t", -1));
            }
        }
        return out;
    }

    private static long readProcKb(String key) {
        try {
            for (String line : Files.readAllLines(Paths.get("/proc/self/status"), StandardCharsets.UTF_8)) {
                if (line.startsWith(key)) {
                    String[] parts = line.trim().split("\\s+");
                    return Long.parseLong(parts[1]);
                }
            }
        } catch (Exception ignored) {
        }
        return 0L;
    }

    private static String unesc(String s) {
        return s.replace("\\n", "\n").replace("\\t", "\t").replace("\\\\", "\\");
    }

    private static String jsonEsc(String s) {
        StringBuilder sb = new StringBuilder(s.length() + 4);
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\') sb.append("\\\\");
            else if (c == '"') sb.append("\\\"");
            else if (c == '\n') sb.append("\\n");
            else if (c == '\r') sb.append("\\r");
            else if (c == '\t') sb.append("\\t");
            else if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
            else sb.append(c);
        }
        return sb.toString();
    }

    private static Query parseLexQuery(String text) throws Exception {
        String safe = QueryParser.escape(text.trim());
        QueryParser qp = new QueryParser("body", analyzer);
        qp.setDefaultOperator(QueryParser.Operator.OR);
        return qp.parse(safe.isEmpty() ? "empty" : safe);
    }

    private static String[] searchLexIds(IndexSearcher is, String text, int top) throws Exception {
        Query q = parseLexQuery(text);
        TopScoreDocCollectorManager mgr = new TopScoreDocCollectorManager(top, top);
        TopDocs td = is.search(q, mgr);
        StoredFields sf = is.storedFields();
        String[] ids = new String[td.scoreDocs.length];
        Set<String> need = Set.of("doc_id");
        for (int i = 0; i < td.scoreDocs.length; i++) {
            ids[i] = sf.document(td.scoreDocs[i].doc, need).get("doc_id");
        }
        return ids;
    }

    private static String[] searchVecIds(IndexSearcher is, float[] vec, int top) throws Exception {
        int ef = Math.max(top * 4, 64);
        KnnFloatVectorQuery kq = new KnnFloatVectorQuery("vec", vec, ef);
        TopDocs td = is.search(kq, top);
        StoredFields sf = is.storedFields();
        String[] ids = new String[td.scoreDocs.length];
        Set<String> need = Set.of("doc_id");
        for (int i = 0; i < td.scoreDocs.length; i++) {
            ids[i] = sf.document(td.scoreDocs[i].doc, need).get("doc_id");
        }
        return ids;
    }

    private static String[] searchHybridIds(IndexSearcher is, String text, float[] vec, int top) throws Exception {
        int cand = Math.max(top * 10, 64);
        Query lq = parseLexQuery(text);
        TopDocs ltd = is.search(lq, new TopScoreDocCollectorManager(cand, cand));
        KnnFloatVectorQuery kq = new KnnFloatVectorQuery("vec", vec, cand);
        TopDocs vtd = is.search(kq, cand);
        Map<Integer, Double> scores = new HashMap<>(cand * 2);
        for (int i = 0; i < ltd.scoreDocs.length; i++) {
            int doc = ltd.scoreDocs[i].doc;
            scores.put(doc, scores.getOrDefault(doc, 0.0) + 1.0 / (60.0 + i + 1));
        }
        for (int i = 0; i < vtd.scoreDocs.length; i++) {
            int doc = vtd.scoreDocs[i].doc;
            scores.put(doc, scores.getOrDefault(doc, 0.0) + 1.0 / (60.0 + i + 1));
        }
        List<Map.Entry<Integer, Double>> entries = new ArrayList<>(scores.entrySet());
        entries.sort((a, b) -> Double.compare(b.getValue(), a.getValue()));
        int lim = Math.min(top, entries.size());
        StoredFields sf = is.storedFields();
        Set<String> need = Set.of("doc_id");
        String[] ids = new String[lim];
        for (int i = 0; i < lim; i++) {
            ids[i] = sf.document(entries.get(i).getKey(), need).get("doc_id");
        }
        return ids;
    }

    private static void closeAll() throws Exception {
        if (reader != null) { reader.close(); reader = null; }
        if (writer != null) { writer.close(); writer = null; }
        if (dir != null) { dir.close(); dir = null; }
        searcher = null;
    }

    private static double percentile(double[] sorted, double p) {
        if (sorted.length == 0) return 0.0;
        double idx = (p / 100.0) * (sorted.length - 1);
        int lo = (int) Math.floor(idx);
        int hi = Math.min(sorted.length - 1, lo + 1);
        double w = idx - lo;
        return sorted[lo] * (1.0 - w) + sorted[hi] * w;
    }

    private static String idsJson(String[] ids) {
        StringBuilder sb = new StringBuilder();
        sb.append('[');
        for (int i = 0; i < ids.length; i++) {
            if (i > 0) sb.append(',');
            sb.append('"').append(jsonEsc(ids[i])).append('"');
        }
        sb.append(']');
        return sb.toString();
    }

    private static void handleBuild(String[] parts, PrintWriter out) throws Exception {
        closeAll();
        Path idxDir = Paths.get(parts[1]);
        Path docsPath = Paths.get(parts[2]);
        Path docVecsPath = Paths.get(parts[3]);
        Path qPath = Paths.get(parts[4]);
        Path qVecsPath = Paths.get(parts[5]);
        boolean withVecs = Boolean.parseBoolean(parts[6]);

        if (Files.exists(idxDir)) {
            Files.walk(idxDir).sorted(Comparator.reverseOrder()).forEach(p -> {
                try { Files.deleteIfExists(p); } catch (Exception ignored) {}
            });
        }
        Files.createDirectories(idxDir);
        analyzer = new EnglishAnalyzer();
        List<String[]> docs = loadTsv(docsPath);
        float[][] dvecs = withVecs ? loadFloat32Matrix(docVecsPath, 0) : null;
        if (dvecs != null && dvecs.length > 0) dim = dvecs[0].length;

        List<String[]> qs = loadTsv(qPath);
        qtexts = new String[qs.size()];
        for (int i = 0; i < qs.size(); i++) {
            qtexts[i] = unesc(qs.get(i)[1]);
        }
        qvecs = withVecs ? loadFloat32Matrix(qVecsPath, dim) : new float[0][0];

        long t0 = System.nanoTime();
        dir = MMapDirectory.open(idxDir);
        IndexWriterConfig cfg = new IndexWriterConfig(analyzer);
        cfg.setSimilarity(new BM25Similarity());
        cfg.setRAMBufferSizeMB(256.0);
        writer = new IndexWriter(dir, cfg);
        for (int i = 0; i < docs.size(); i++) {
            String[] row = docs.get(i);
            Document d = new Document();
            d.add(new StringField("doc_id", row[0], Field.Store.YES));
            String title = unesc(row[1]);
            String body = unesc(row[2]);
            d.add(new TextField("body", title + "\n" + body, Field.Store.NO));
            if (dvecs != null) {
                d.add(new KnnFloatVectorField("vec", dvecs[i], VectorSimilarityFunction.DOT_PRODUCT));
            }
            writer.addDocument(d);
        }
        writer.forceMerge(1);
        writer.commit();
        reader = DirectoryReader.open(writer);
        searcher = new IndexSearcher(reader);
        searcher.setSimilarity(new BM25Similarity());
        double buildMs = (System.nanoTime() - t0) / 1_000_000.0;
        out.printf("{\"ok\":true,\"docs\":%d,\"queries\":%d,\"build_ms\":%.3f,\"rss_kb\":%d,\"hwm_kb\":%d}%n",
            docs.size(), qtexts.length, buildMs, readProcKb("VmRSS:"), readProcKb("VmHWM:"));
    }

    private static void handleBenchBatch(String mode, int top, int warmup, int repeat, boolean includeHits, PrintWriter out) throws Exception {
        int n = qtexts.length;
        for (int i = 0; i < warmup; i++) {
            int qi = i % n;
            if ("lex".equals(mode)) searchLexIds(searcher, qtexts[qi], top);
            else if ("vec".equals(mode)) searchVecIds(searcher, qvecs[qi], top);
            else searchHybridIds(searcher, qtexts[qi], qvecs[qi], top);
        }
        double[] lats = new double[n * repeat];
        StringBuilder hitsSb = new StringBuilder();
        if (includeHits) hitsSb.append('[');
        long tot0 = System.nanoTime();
        int idx = 0;
        for (int r = 0; r < repeat; r++) {
            for (int i = 0; i < n; i++) {
                long t0 = System.nanoTime();
                String[] ids;
                if ("lex".equals(mode)) ids = searchLexIds(searcher, qtexts[i], top);
                else if ("vec".equals(mode)) ids = searchVecIds(searcher, qvecs[i], top);
                else ids = searchHybridIds(searcher, qtexts[i], qvecs[i], top);
                lats[idx++] = (System.nanoTime() - t0) / 1_000_000.0;
                if (includeHits && r == 0) {
                    if (i > 0) hitsSb.append(',');
                    hitsSb.append(idsJson(ids));
                }
            }
        }
        double wallMs = (System.nanoTime() - tot0) / 1_000_000.0;
        if (includeHits) hitsSb.append(']');
        Arrays.sort(lats);
        double qps = (n * repeat) / Math.max(0.000001, wallMs / 1000.0);
        out.printf("{\"ok\":true,\"mode\":\"%s\",\"n\":%d,\"wall_ms\":%.3f,\"qps\":%.2f,\"p50_ms\":%.4f,\"p95_ms\":%.4f,\"p99_ms\":%.4f,\"rss_kb\":%d,\"hwm_kb\":%d,\"hits\":%s}%n",
            mode, lats.length, wallMs, qps,
            percentile(lats, 50), percentile(lats, 95), percentile(lats, 99),
            readProcKb("VmRSS:"), readProcKb("VmHWM:"),
            includeHits ? hitsSb.toString() : "[]");
    }

    private static void handleConcurrent(String mode, int top, int workers, int totalQueries, PrintWriter out) throws Exception {
        ExecutorService pool = Executors.newFixedThreadPool(workers);
        try {
            int per = Math.max(1, totalQueries / workers);
            List<Callable<Integer>> tasks = new ArrayList<>();
            long t0 = System.nanoTime();
            for (int w = 0; w < workers; w++) {
                final int wf = w;
                tasks.add(() -> {
                    int ok = 0;
                    for (int i = 0; i < per; i++) {
                        int qi = (wf * 31 + i) % qtexts.length;
                        if ("lex".equals(mode)) searchLexIds(searcher, qtexts[qi], top);
                        else if ("vec".equals(mode)) searchVecIds(searcher, qvecs[qi], top);
                        else searchHybridIds(searcher, qtexts[qi], qvecs[qi], top);
                        ok++;
                    }
                    return ok;
                });
            }
            int done = 0;
            for (Future<Integer> f : pool.invokeAll(tasks)) done += f.get();
            double wallMs = (System.nanoTime() - t0) / 1_000_000.0;
            double qps = done / Math.max(0.000001, wallMs / 1000.0);
            out.printf("{\"ok\":true,\"mode\":\"%s\",\"workers\":%d,\"queries\":%d,\"wall_ms\":%.3f,\"qps\":%.2f,\"rss_kb\":%d,\"hwm_kb\":%d}%n",
                mode, workers, done, wallMs, qps, readProcKb("VmRSS:"), readProcKb("VmHWM:"));
        } finally {
            pool.shutdownNow();
        }
    }

    private static void handleUpdate(String docId, String title, String body, int vecIdx, PrintWriter out) throws Exception {
        long t0 = System.nanoTime();
        Document d = new Document();
        d.add(new StringField("doc_id", docId, Field.Store.YES));
        d.add(new TextField("body", title + "\n" + body, Field.Store.NO));
        if (vecIdx >= 0 && vecIdx < qvecs.length) {
            d.add(new KnnFloatVectorField("vec", qvecs[vecIdx], VectorSimilarityFunction.DOT_PRODUCT));
        }
        writer.updateDocument(new Term("doc_id", docId), d);
        writer.commit();
        DirectoryReader next = DirectoryReader.openIfChanged(reader, writer, true);
        if (next != null) {
            reader.close();
            reader = next;
            searcher = new IndexSearcher(reader);
            searcher.setSimilarity(new BM25Similarity());
        }
        double ms = (System.nanoTime() - t0) / 1_000_000.0;
        out.printf("{\"ok\":true,\"update_ms\":%.3f,\"rss_kb\":%d,\"hwm_kb\":%d}%n",
            ms, readProcKb("VmRSS:"), readProcKb("VmHWM:"));
    }

    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        PrintWriter out = new PrintWriter(System.out, true, StandardCharsets.UTF_8);
        String line;
        while ((line = in.readLine()) != null) {
            if (line.isEmpty()) continue;
            String[] parts = line.split("\t", -1);
            String cmd = parts[0];
            try {
                if ("build".equals(cmd)) {
                    handleBuild(parts, out);
                } else if ("bench".equals(cmd)) {
                    handleBenchBatch(parts[1], Integer.parseInt(parts[2]), Integer.parseInt(parts[3]),
                        Integer.parseInt(parts[4]), Boolean.parseBoolean(parts[5]), out);
                } else if ("concurrent".equals(cmd)) {
                    handleConcurrent(parts[1], Integer.parseInt(parts[2]), Integer.parseInt(parts[3]),
                        Integer.parseInt(parts[4]), out);
                } else if ("update".equals(cmd)) {
                    handleUpdate(parts[1], unesc(parts[2]), unesc(parts[3]), Integer.parseInt(parts[4]), out);
                } else if ("stats".equals(cmd)) {
                    out.printf("{\"ok\":true,\"rss_kb\":%d,\"hwm_kb\":%d,\"num_docs\":%d}%n",
                        readProcKb("VmRSS:"), readProcKb("VmHWM:"), reader != null ? reader.numDocs() : 0);
                } else if ("quit".equals(cmd)) {
                    break;
                } else {
                    out.printf("{\"ok\":false,\"error\":\"unknown cmd %s\"}%n", jsonEsc(cmd));
                }
            } catch (Exception e) {
                out.printf("{\"ok\":false,\"error\":\"%s\"}%n", jsonEsc(e.toString()));
            }
        }
        closeAll();
    }
}
