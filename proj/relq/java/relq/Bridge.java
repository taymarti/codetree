package relq;

import io.deephaven.chunk.*;
import io.deephaven.chunk.attributes.Values;
import io.deephaven.engine.context.ExecutionContext;
import io.deephaven.engine.rowset.*;
import io.deephaven.engine.rowset.chunkattributes.OrderedRowKeys;
import io.deephaven.engine.table.*;
import io.deephaven.engine.table.impl.InstrumentedTableUpdateListenerAdapter;
import io.deephaven.engine.table.impl.sources.ReinterpretUtils;
import io.deephaven.engine.updategraph.TerminalNotification;
import io.deephaven.engine.updategraph.UpdateGraph;
import io.deephaven.util.QueryConstants;
import io.deephaven.util.SafeCloseable;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.util.*;

/**
 * Streams the changes of Deephaven tables to a Rust engine in the same process.
 *
 * Every value travels as 8 bytes in a direct buffer that Rust copies before the call returns, so the update graph
 * thread only pays for the copy. All changes of one update cycle are committed together, after the last listener ran.
 */
public final class Bridge {
    private static native long address(ByteBuffer b);
    private static native void symbol(long h, long addr, int len);
    private static native void rows(long h, int table, boolean removed, long keys, long[] cols, int n);
    private static native void shift(long h, int table, long begin, long end, long delta);
    private static native void commit(long h, long nanos);
    private static native void fail(long h, long addr, int len);

    private static final int N = 1 << 14;
    private static final long NULL = Long.MIN_VALUE;

    public static void load(String library) { System.load(library); }

    private final long h;
    private final UpdateGraph graph;
    private final List<Listener> listeners = new ArrayList<>();
    private final Map<String, Integer> symbols = new HashMap<>();
    private ByteBuffer text = direct(1 << 12);
    private long nanos;
    private boolean pending;

    private volatile Thread busy;
    private volatile Throwable error;

    /**
     * Attach to all tables at one consistent point: no update cycle runs between the snapshots and the first change.
     *
     * Runs on its own thread; poll {@link #ready()}. A Python caller holds the GIL, and a cycle that is running a
     * Python listener needs the GIL to finish, so waiting for the update graph lock on the caller's thread deadlocks.
     */
    public Bridge(long handle, Table[] tables, String[][] columns, boolean[] append) {
        h = handle;
        graph = tables[0].getUpdateGraph();
        run(() -> attach(tables, columns, append));
    }

    private void run(Runnable r) {
        final ExecutionContext ec = ExecutionContext.getContext(); // the caller's: it names the update graph
        busy = new Thread(() -> { try (SafeCloseable ignored = ec.open()) { r.run(); } catch (Throwable e) { error = e; } finally { busy = null; } }, "relq-bridge");
        busy.setDaemon(true);
        busy.start();
    }

    /** True once the last attach or close finished; throws if it failed. */
    public boolean ready() {
        if (busy != null) return false;
        if (error != null) throw new IllegalStateException(error);
        return true;
    }

    private void attach(Table[] tables, String[][] columns, boolean[] append) {
        graph.sharedLock().doLocked(() -> {
            for (int i = 0; i < tables.length; i++) {
                if (tables[i].isRefreshing() && tables[i].getUpdateGraph() != graph) throw new IllegalArgumentException("tables belong to different update graphs");
                Listener l = new Listener(tables[i], columns[i], i, append[i]);
                l.send(tables[i].getRowSet());
                if (tables[i].isRefreshing()) { tables[i].addUpdateListener(l); listeners.add(l); }
            }
            commit(h, 0);
        });
    }

    public void close() {
        run(() -> {
            graph.sharedLock().doLocked(() -> { for (Listener l : listeners) l.table.removeUpdateListener(l); });
            listeners.clear();
        });
    }

    private static ByteBuffer direct(int bytes) { return ByteBuffer.allocateDirect(bytes).order(ByteOrder.nativeOrder()); }

    private int bytes(String s) {
        byte[] b = s.getBytes(StandardCharsets.UTF_8);
        if (b.length > text.capacity()) text = direct(b.length * 2);
        text.clear();
        text.put(b);
        return b.length;
    }

    /** Strings cross once each; after that only their code does. */
    private long code(Object o) {
        if (o == null) return NULL;
        String s = o.toString();
        Integer c = symbols.get(s);
        if (c == null) {
            int n = bytes(s);
            symbol(h, address(text), n);
            symbols.put(s, c = symbols.size());
        }
        return c;
    }

    private final class Listener extends InstrumentedTableUpdateListenerAdapter {
        final Table table;
        final int id;
        final boolean append;
        final ColumnSource<?>[] src;
        final ChunkSource.FillContext[] ctx;
        final WritableChunk<Values>[] chunk;
        final ByteBuffer[] buf;
        final long[] at;
        final ByteBuffer keyBuf = direct(N * 8);
        final long keyAt = address(keyBuf);
        final WritableLongChunk<OrderedRowKeys> keys = WritableLongChunk.makeWritableChunk(N);

        @SuppressWarnings("unchecked")
        Listener(Table t, String[] cols, int id, boolean append) {
            super("relq", t, false);
            this.table = t;
            this.id = id;
            this.append = append;
            int k = cols.length;
            src = new ColumnSource[k]; ctx = new ChunkSource.FillContext[k]; chunk = new WritableChunk[k]; buf = new ByteBuffer[k]; at = new long[k];
            for (int i = 0; i < k; i++) {
                src[i] = ReinterpretUtils.maybeConvertToPrimitive((ColumnSource<?>) t.getColumnSource(cols[i])); // Instant to long, Boolean to byte
                ctx[i] = src[i].makeFillContext(N);
                chunk[i] = src[i].getChunkType().makeWritableChunk(N);
                buf[i] = direct(N * 8);
                at[i] = address(buf[i]);
            }
        }

        @Override
        public void onUpdate(TableUpdate u) {
            synchronized (Bridge.this) { // listeners may run in parallel
                long t0 = System.nanoTime();
                if (!append) {
                    if (u.removed().isNonempty()) keysOnly(u.removed());
                    if (u.shifted().nonempty()) u.shifted().apply((b, e, d) -> shift(h, id, b, e, d));
                    if (u.modified().isNonempty()) send(u.modified());
                }
                if (u.added().isNonempty()) send(u.added());
                nanos += System.nanoTime() - t0;
                if (!pending) {
                    pending = true;
                    graph.addNotification(new TerminalNotification() {
                        @Override public void run() {
                            synchronized (Bridge.this) { pending = false; commit(h, nanos); nanos = 0; }
                        }
                    });
                }
            }
        }

        @Override
        public void onFailureInternal(Throwable e, Entry source) {
            synchronized (Bridge.this) { int n = bytes("Deephaven table failed: " + e); fail(h, address(text), n); }
        }

        void keysOnly(RowSequence rows) {
            each(rows, rs -> rows(h, id, true, keyAt, at, rs.intSize()));
        }

        void send(RowSequence rows) {
            each(rows, rs -> {
                for (int i = 0; i < src.length; i++) { src[i].fillChunk(ctx[i], chunk[i], rs); pack(chunk[i], buf[i], rs.intSize()); }
                rows(h, id, false, keyAt, at, rs.intSize());
            });
        }

        private void each(RowSequence rows, java.util.function.Consumer<RowSequence> f) {
            try (RowSequence.Iterator it = rows.getRowSequenceIterator()) {
                while (it.hasMore()) {
                    RowSequence rs = it.getNextRowSequenceWithLength(N);
                    rs.fillRowKeyChunk(keys);
                    keys.copyToTypedBuffer(0, keyBuf.asLongBuffer(), 0, rs.intSize());
                    f.accept(rs);
                }
            }
        }

        private void pack(WritableChunk<Values> c, ByteBuffer b, int n) {
            LongBuffer l = b.asLongBuffer();
            switch (c.getChunkType()) {
                case Long: c.asLongChunk().copyToTypedBuffer(0, l, 0, n); break;
                case Double: c.asDoubleChunk().copyToTypedBuffer(0, b.asDoubleBuffer(), 0, n); break;
                case Int: { IntChunk<Values> x = c.asIntChunk(); for (int i = 0; i < n; i++) { int v = x.get(i); l.put(i, v == QueryConstants.NULL_INT ? NULL : v); } break; }
                case Short: { ShortChunk<Values> x = c.asShortChunk(); for (int i = 0; i < n; i++) { short v = x.get(i); l.put(i, v == QueryConstants.NULL_SHORT ? NULL : v); } break; }
                case Byte: { ByteChunk<Values> x = c.asByteChunk(); for (int i = 0; i < n; i++) { byte v = x.get(i); l.put(i, v == QueryConstants.NULL_BYTE ? NULL : v); } break; }
                case Float: { FloatChunk<Values> x = c.asFloatChunk(); DoubleBuffer d = b.asDoubleBuffer(); for (int i = 0; i < n; i++) { float v = x.get(i); d.put(i, v == QueryConstants.NULL_FLOAT ? QueryConstants.NULL_DOUBLE : v); } break; }
                case Object: { ObjectChunk<Object, Values> x = c.asObjectChunk(); for (int i = 0; i < n; i++) l.put(i, code(x.get(i))); break; }
                default: throw new UnsupportedOperationException("column type " + c.getChunkType());
            }
        }
    }
}
