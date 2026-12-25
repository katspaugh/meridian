/* meridian-ts: native Tree-sitter AST extractor for Meridian's code graph indexer.
 *
 * Commands:
 *   meridian-ts --version
 *   meridian-ts parse   (reads JSONL requests on stdin, emits JSONL results on stdout)
 *
 * Request line:  {"id":"...","lang":"swift|python|typescript|tsx|javascript|go|rust","content":"..."}
 * Response line: {"id":"...","ok":true,"lines":N,"defs":[...],"refs":[...]}
 */
#define _POSIX_C_SOURCE 200809L
#include <ctype.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <tree_sitter/api.h>

const TSLanguage *tree_sitter_swift(void);
const TSLanguage *tree_sitter_python(void);
const TSLanguage *tree_sitter_typescript(void);
const TSLanguage *tree_sitter_tsx(void);
const TSLanguage *tree_sitter_javascript(void);
const TSLanguage *tree_sitter_go(void);
const TSLanguage *tree_sitter_rust(void);

typedef enum {
    LANG_NONE = 0,
    LANG_SWIFT,
    LANG_PYTHON,
    LANG_TS,
    LANG_TSX,
    LANG_JS,
    LANG_GO,
    LANG_RUST
} LangId;

typedef struct {
    char *data;
    size_t len;
    size_t cap;
} Buf;

/* Without memory the file cannot be reported. Ending here loses only that file: the caller sees which records arrived
 * and starts this helper again for the files after it. */
static void *checked(void *memory) {
    if (!memory) {
        fputs("meridian-ts: out of memory\n", stderr);
        exit(3);
    }
    return memory;
}

static void buf_init(Buf *b) {
    b->cap = 1024;
    b->len = 0;
    b->data = (char *)checked(malloc(b->cap));
    b->data[0] = '\0';
}

static void buf_free(Buf *b) {
    free(b->data);
    b->data = NULL;
    b->len = b->cap = 0;
}

static void buf_reserve(Buf *b, size_t extra) {
    if (b->len + extra + 1 <= b->cap) return;
    size_t ncap = b->cap;
    while (ncap < b->len + extra + 1) ncap *= 2;
    b->data = (char *)checked(realloc(b->data, ncap));
    b->cap = ncap;
}

static void buf_puts(Buf *b, const char *s) {
    size_t n = strlen(s);
    buf_reserve(b, n);
    memcpy(b->data + b->len, s, n);
    b->len += n;
    b->data[b->len] = '\0';
}

static void buf_putc(Buf *b, char c) {
    buf_reserve(b, 1);
    b->data[b->len++] = c;
    b->data[b->len] = '\0';
}

static void buf_put_int(Buf *b, uint32_t v) {
    char tmp[32];
    snprintf(tmp, sizeof(tmp), "%u", v);
    buf_puts(b, tmp);
}

static void buf_put_json_str(Buf *b, const char *s) {
    buf_putc(b, '"');
    if (s) {
        for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
            unsigned char c = *p;
            if (c == '"') buf_puts(b, "\\\"");
            else if (c == '\\') buf_puts(b, "\\\\");
            else if (c == '\b') buf_puts(b, "\\b");
            else if (c == '\f') buf_puts(b, "\\f");
            else if (c == '\n') buf_puts(b, "\\n");
            else if (c == '\r') buf_puts(b, "\\r");
            else if (c == '\t') buf_puts(b, "\\t");
            else if (c < 0x20) {
                char esc[8];
                snprintf(esc, sizeof(esc), "\\u%04x", (unsigned)c);
                buf_puts(b, esc);
            } else {
                buf_putc(b, (char)c);
            }
        }
    }
    buf_putc(b, '"');
}

/* --- Minimal JSON request field extractor --- */

static void append_utf8(Buf *b, uint32_t cp) {
    if (cp <= 0x7F) {
        buf_putc(b, (char)cp);
    } else if (cp <= 0x7FF) {
        buf_putc(b, (char)(0xC0 | (cp >> 6)));
        buf_putc(b, (char)(0x80 | (cp & 0x3F)));
    } else if (cp <= 0xFFFF) {
        buf_putc(b, (char)(0xE0 | (cp >> 12)));
        buf_putc(b, (char)(0x80 | ((cp >> 6) & 0x3F)));
        buf_putc(b, (char)(0x80 | (cp & 0x3F)));
    } else if (cp <= 0x10FFFF) {
        buf_putc(b, (char)(0xF0 | (cp >> 18)));
        buf_putc(b, (char)(0x80 | ((cp >> 12) & 0x3F)));
        buf_putc(b, (char)(0x80 | ((cp >> 6) & 0x3F)));
        buf_putc(b, (char)(0x80 | (cp & 0x3F)));
    }
}

static int hex_val(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool parse_hex4(const char *p, uint32_t *out) {
    uint32_t v = 0;
    for (int i = 0; i < 4; i++) {
        int h = hex_val(p[i]);
        if (h < 0) return false;
        v = (v << 4) | (uint32_t)h;
    }
    *out = v;
    return true;
}

static const char *parse_json_string(const char *p, Buf *out) {
    if (*p != '"') return NULL;
    p++;
    while (*p && *p != '"') {
        if (*p == '\\') {
            p++;
            if (!*p) return NULL;
            switch (*p) {
                case '"': buf_putc(out, '"'); p++; break;
                case '\\': buf_putc(out, '\\'); p++; break;
                case '/': buf_putc(out, '/'); p++; break;
                case 'b': buf_putc(out, '\b'); p++; break;
                case 'f': buf_putc(out, '\f'); p++; break;
                case 'n': buf_putc(out, '\n'); p++; break;
                case 'r': buf_putc(out, '\r'); p++; break;
                case 't': buf_putc(out, '\t'); p++; break;
                case 'u': {
                    uint32_t cp = 0;
                    if (!parse_hex4(p + 1, &cp)) return NULL;
                    p += 5;
                    if (cp >= 0xD800 && cp <= 0xDBFF && p[0] == '\\' && p[1] == 'u') {
                        uint32_t low = 0;
                        if (parse_hex4(p + 2, &low) && low >= 0xDC00 && low <= 0xDFFF) {
                            cp = 0x10000 + (((cp - 0xD800) << 10) | (low - 0xDC00));
                            p += 6;
                        }
                    }
                    append_utf8(out, cp);
                    break;
                }
                default: buf_putc(out, *p); p++; break;
            }
        } else {
            buf_putc(out, *p++);
        }
    }
    if (*p != '"') return NULL;
    return p + 1;
}

static const char *skip_ws(const char *p) {
    while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
    return p;
}

static const char *skip_json_value(const char *p) {
    p = skip_ws(p);
    if (*p == '"') {
        Buf tmp; buf_init(&tmp);
        p = parse_json_string(p, &tmp);
        buf_free(&tmp);
        return p;
    }
    if (*p == '{' || *p == '[') {
        char open = *p, close = (open == '{') ? '}' : ']';
        int depth = 1;
        p++;
        while (*p && depth > 0) {
            if (*p == '"') {
                Buf tmp; buf_init(&tmp);
                p = parse_json_string(p, &tmp);
                buf_free(&tmp);
                if (!p) return NULL;
            } else {
                if (*p == open) depth++;
                else if (*p == close) depth--;
                p++;
            }
        }
        return depth == 0 ? p : NULL;
    }
    while (*p && *p != ',' && *p != '}' && *p != ']' && !isspace((unsigned char)*p)) p++;
    return p;
}

typedef struct {
    Buf id;
    Buf lang;
    Buf content;
    bool has_content;
} Request;

static bool parse_request(const char *line, Request *req) {
    buf_init(&req->id);
    buf_init(&req->lang);
    buf_init(&req->content);
    req->has_content = false;

    const char *p = skip_ws(line);
    if (*p != '{') return false;
    p++;
    while (*p) {
        p = skip_ws(p);
        if (*p == '}') return true;
        if (*p == ',') { p++; continue; }
        Buf key; buf_init(&key);
        p = parse_json_string(p, &key);
        if (!p) { buf_free(&key); return false; }
        p = skip_ws(p);
        if (*p != ':') { buf_free(&key); return false; }
        p = skip_ws(p + 1);
        if (*p == '"' && strcmp(key.data, "id") == 0) {
            req->id.len = 0; req->id.data[0] = '\0';
            p = parse_json_string(p, &req->id);
        } else if (*p == '"' && strcmp(key.data, "lang") == 0) {
            req->lang.len = 0; req->lang.data[0] = '\0';
            p = parse_json_string(p, &req->lang);
        } else if (*p == '"' && strcmp(key.data, "content") == 0) {
            req->content.len = 0; req->content.data[0] = '\0';
            p = parse_json_string(p, &req->content);
            req->has_content = (p != NULL);
        } else {
            p = skip_json_value(p);
        }
        buf_free(&key);
        if (!p) return false;
    }
    return false;
}

static void free_request(Request *req) {
    buf_free(&req->id);
    buf_free(&req->lang);
    buf_free(&req->content);
}

/* --- Monotonic 2 s deadlines, one for parsing a file and one for walking its tree --- */

typedef struct {
    struct timespec deadline;
    bool timed_out;
} ParseDeadline;

static void start_deadline(ParseDeadline *d) {
    clock_gettime(CLOCK_MONOTONIC, &d->deadline);
    d->deadline.tv_sec += 2;
    d->timed_out = false;
}

static bool past_deadline(ParseDeadline *d) {
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    if (now.tv_sec > d->deadline.tv_sec ||
        (now.tv_sec == d->deadline.tv_sec && now.tv_nsec >= d->deadline.tv_nsec)) {
        d->timed_out = true;
        return true;
    }
    return false;
}

static bool check_deadline(TSParseState *state) {
    return past_deadline((ParseDeadline *)state->payload);
}

typedef struct {
    const char *data;
    size_t len;
} StrInput;

static const char *str_read(void *payload, uint32_t byte_index, TSPoint position, uint32_t *bytes_read) {
    (void)position;
    StrInput *in = (StrInput *)payload;
    if (byte_index >= in->len) {
        *bytes_read = 0;
        return "";
    }
    *bytes_read = (uint32_t)(in->len - byte_index);
    return in->data + byte_index;
}

/* --- AST extraction context --- */

#define MAX_DEFS 50000
#define MAX_REFS 100000
#define MAX_DEPTH 256

typedef struct {
    const char *src;
    size_t src_len;
    LangId lang;
    Buf defs;
    Buf refs;
    int def_count;
    int ref_count;
    uint32_t steps;
    ParseDeadline limit;
} Ctx;

static void node_text(const Ctx *c, TSNode n, char *out, size_t max_len) {
    if (ts_node_is_null(n) || max_len == 0) {
        if (max_len) out[0] = '\0';
        return;
    }
    uint32_t s = ts_node_start_byte(n);
    uint32_t e = ts_node_end_byte(n);
    if (s > c->src_len) s = (uint32_t)c->src_len;
    if (e > c->src_len) e = (uint32_t)c->src_len;
    if (e < s) e = s;
    size_t nbytes = e - s;
    if (nbytes >= max_len) nbytes = max_len - 1;
    memcpy(out, c->src + s, nbytes);
    out[nbytes] = '\0';
}

static bool is_type(TSNode n, const char *t) {
    return !ts_node_is_null(n) && strcmp(ts_node_type(n), t) == 0;
}

static TSNode field(TSNode n, const char *name) {
    return ts_node_child_by_field_name(n, name, (uint32_t)strlen(name));
}

static TSNode find_first_type(TSNode n, const char *type_name, int max_depth) {
    if (ts_node_is_null(n) || max_depth < 0) return (TSNode){0};
    if (strcmp(ts_node_type(n), type_name) == 0) return n;
    TSNode found = {0};
    TSTreeCursor cursor = ts_tree_cursor_new(n);
    for (bool more = ts_tree_cursor_goto_first_child(&cursor); more && ts_node_is_null(found);
         more = ts_tree_cursor_goto_next_sibling(&cursor)) {
        TSNode child = ts_tree_cursor_current_node(&cursor);
        if (ts_node_is_named(child)) found = find_first_type(child, type_name, max_depth - 1);
    }
    ts_tree_cursor_delete(&cursor);
    return found;
}

static void extract_signature(const Ctx *c, TSNode n, char *out, size_t max_len) {
    uint32_t s = ts_node_start_byte(n);
    uint32_t e = ts_node_end_byte(n);
    if (s > c->src_len) s = (uint32_t)c->src_len;
    if (e > c->src_len) e = (uint32_t)c->src_len;
    size_t pos = 0;
    bool in_ws = false;
    for (uint32_t i = s; i < e && pos + 1 < max_len; i++) {
        char ch = c->src[i];
        if (ch == '{') break;
        if (c->lang == LANG_PYTHON && ch == ':' && (i + 1 >= e || c->src[i + 1] == '\n' || c->src[i + 1] == '\r')) {
            out[pos++] = ':';
            break;
        }
        if (ch == '\n' || ch == '\r' || ch == '\t' || ch == ' ') {
            if (!in_ws && pos > 0) {
                out[pos++] = ' ';
                in_ws = true;
            }
        } else {
            out[pos++] = ch;
            in_ws = false;
        }
    }
    while (pos > 0 && out[pos - 1] == ' ') pos--;
    out[pos] = '\0';
}

static void clean_comment(const char *raw, char *out, size_t max_len) {
    size_t pos = 0;
    bool in_ws = false;
    const char *p = raw;
    while (*p && pos + 1 < max_len) {
        if (*p == '/' && (p[1] == '/' || p[1] == '*')) { p += 2; continue; }
        if (*p == '*' && p[1] == '/') { p += 2; continue; }
        if (*p == '#' && (pos == 0 || in_ws)) { p++; continue; }
        if (*p == '"' && p[1] == '"' && p[2] == '"') { p += 3; continue; }
        if (*p == '\'' && p[1] == '\'' && p[2] == '\'') { p += 3; continue; }
        if (*p == '\n' || *p == '\r' || *p == '\t' || *p == ' ' || (*p == '*' && in_ws)) {
            if (!in_ws && pos > 0) { out[pos++] = ' '; in_ws = true; }
            p++;
        } else {
            out[pos++] = *p++;
            in_ws = false;
        }
    }
    while (pos > 0 && (out[pos - 1] == ' ' || out[pos - 1] == '"' || out[pos - 1] == '\'')) pos--;
    out[pos] = '\0';
}

static void extract_doc(const Ctx *c, TSNode n, char *out, size_t max_len) {
    out[0] = '\0';
    if (c->lang == LANG_PYTHON) {
        TSNode body = field(n, "body");
        if (!ts_node_is_null(body) && ts_node_named_child_count(body) > 0) {
            TSNode first = ts_node_named_child(body, 0);
            if (is_type(first, "expression_statement") && ts_node_named_child_count(first) > 0) {
                TSNode s = ts_node_named_child(first, 0);
                if (is_type(s, "string")) {
                    char raw[320];
                    node_text(c, s, raw, sizeof(raw));
                    clean_comment(raw, out, max_len);
                    return;
                }
            }
        }
    }
    TSNode prev = ts_node_prev_sibling(n);
    if (!ts_node_is_null(prev)) {
        const char *pt = ts_node_type(prev);
        if (strstr(pt, "comment") != NULL) {
            uint32_t prev_end = ts_node_end_point(prev).row;
            uint32_t cur_start = ts_node_start_point(n).row;
            if (cur_start >= prev_end && cur_start - prev_end <= 2) {
                char raw[320];
                node_text(c, prev, raw, sizeof(raw));
                clean_comment(raw, out, max_len);
            }
        }
    }
}

static void emit_def(Ctx *c, const char *name, const char *parent, const char *kind,
                     TSNode n, const char *qname_out_buf, size_t qname_cap) {
    (void)qname_out_buf; (void)qname_cap;
    if (!name || !name[0] || c->def_count >= MAX_DEFS) return;
    char qname[256];
    if (parent && parent[0]) snprintf(qname, sizeof(qname), "%s.%s", parent, name);
    else snprintf(qname, sizeof(qname), "%s", name);

    char sig[164];
    char doc[244];
    extract_signature(c, n, sig, sizeof(sig));
    extract_doc(c, n, doc, sizeof(doc));
    uint32_t start_line = ts_node_start_point(n).row + 1;
    uint32_t end_line = ts_node_end_point(n).row + 1;

    if (c->def_count > 0) buf_putc(&c->defs, ',');
    buf_puts(&c->defs, "{\"name\":"); buf_put_json_str(&c->defs, name);
    buf_puts(&c->defs, ",\"qualified_name\":"); buf_put_json_str(&c->defs, qname);
    buf_puts(&c->defs, ",\"kind\":"); buf_put_json_str(&c->defs, kind);
    buf_puts(&c->defs, ",\"parent\":"); buf_put_json_str(&c->defs, parent ? parent : "");
    buf_puts(&c->defs, ",\"signature\":"); buf_put_json_str(&c->defs, sig);
    buf_puts(&c->defs, ",\"doc\":"); buf_put_json_str(&c->defs, doc);
    buf_puts(&c->defs, ",\"start_line\":"); buf_put_int(&c->defs, start_line);
    buf_puts(&c->defs, ",\"end_line\":"); buf_put_int(&c->defs, end_line);
    buf_putc(&c->defs, '}');
    c->def_count++;
}

static void emit_ref(Ctx *c, const char *name, const char *receiver, const char *kind,
                     uint32_t line, const char *from) {
    if (!name || !name[0] || c->ref_count >= MAX_REFS) return;
    if (c->ref_count > 0) buf_putc(&c->refs, ',');
    buf_puts(&c->refs, "{\"name\":"); buf_put_json_str(&c->refs, name);
    buf_puts(&c->refs, ",\"receiver\":"); buf_put_json_str(&c->refs, receiver ? receiver : "");
    buf_puts(&c->refs, ",\"kind\":"); buf_put_json_str(&c->refs, kind);
    buf_puts(&c->refs, ",\"line\":"); buf_put_int(&c->refs, line);
    buf_puts(&c->refs, ",\"from\":"); buf_put_json_str(&c->refs, from ? from : "");
    buf_putc(&c->refs, '}');
    c->ref_count++;
}

static void make_qname(char *dst, size_t cap, const char *parent, const char *name) {
    if (parent && parent[0]) snprintf(dst, cap, "%s.%s", parent, name);
    else snprintf(dst, cap, "%s", name);
}

static bool is_upper_const(const char *s) {
    size_t len = strlen(s);
    if (len < 2) return false;
    bool has_alpha = false;
    for (size_t i = 0; i < len; i++) {
        unsigned char ch = (unsigned char)s[i];
        if (ch >= 'A' && ch <= 'Z') has_alpha = true;
        else if ((ch >= '0' && ch <= '9') || ch == '_') {}
        else return false;
    }
    return has_alpha;
}

static void walk(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth);

static void walk_children(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    /* A cursor steps to the next sibling directly. ts_node_named_child(n, i) counts from the first child each time,
     * so the flat error node of a large broken file would take minutes. */
    TSTreeCursor cursor = ts_tree_cursor_new(n);
    for (bool more = ts_tree_cursor_goto_first_child(&cursor); more && !c->limit.timed_out;
         more = ts_tree_cursor_goto_next_sibling(&cursor)) {
        TSNode child = ts_tree_cursor_current_node(&cursor);
        if (ts_node_is_named(child)) walk(c, child, enc_type, enc_call, depth + 1);
    }
    ts_tree_cursor_delete(&cursor);
}

/* --- Language-specific handlers --- */

static void walk_swift(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    const char *t = ts_node_type(n);
    const char *from = (enc_call && enc_call[0]) ? enc_call : (enc_type ? enc_type : "");

    if (strcmp(t, "import_declaration") == 0) {
        TSNode id = find_first_type(n, "identifier", 3);
        if (!ts_node_is_null(id)) {
            char name[128];
            node_text(c, id, name, sizeof(name));
            emit_ref(c, name, name, "imports", ts_node_start_point(n).row + 1, "");
        }
        return;
    }
    if (strcmp(t, "protocol_declaration") == 0 || strcmp(t, "class_declaration") == 0) {
        const char *kind = "class";
        if (strcmp(t, "protocol_declaration") == 0) {
            kind = "protocol";
        } else {
            uint32_t raw_cnt = ts_node_child_count(n);
            for (uint32_t i = 0; i < raw_cnt; i++) {
                TSNode ch = ts_node_child(n, i);
                if (ts_node_is_named(ch)) continue;
                const char *kw = ts_node_type(ch);
                if (strcmp(kw, "struct") == 0) { kind = "struct"; break; }
                if (strcmp(kw, "enum") == 0) { kind = "enum"; break; }
                if (strcmp(kw, "actor") == 0) { kind = "class"; break; }
                if (strcmp(kw, "extension") == 0) { kind = "extension"; break; }
                if (strcmp(kw, "class") == 0) { kind = "class"; break; }
            }
        }
        TSNode name_node = field(n, "name");
        TSNode tid = is_type(name_node, "type_identifier") ? name_node : find_first_type(name_node, "type_identifier", 3);
        char name[128] = "";
        node_text(c, tid, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            const char *parent = (strcmp(kind, "extension") == 0) ? "" : enc_type;
            make_qname(qname, sizeof(qname), parent, name);
            emit_def(c, name, parent, kind, n, qname, sizeof(qname));
            uint32_t cnt = ts_node_named_child_count(n);
            for (uint32_t i = 0; i < cnt; i++) {
                TSNode ch = ts_node_named_child(n, i);
                if (is_type(ch, "inheritance_specifier")) {
                    TSNode inh = find_first_type(ch, "type_identifier", 4);
                    char base[128];
                    node_text(c, inh, base, sizeof(base));
                    if (base[0]) emit_ref(c, base, "", "implements", ts_node_start_point(ch).row + 1, qname);
                }
            }
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, qname, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "typealias_declaration") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "type", n, NULL, 0);
        return;
    }
    if (strcmp(t, "function_declaration") == 0 || strcmp(t, "protocol_function_declaration") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, (enc_type && enc_type[0]) ? "method" : "function", n, qname, sizeof(qname));
            walk_children(c, n, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "init_declaration") == 0) {
        char qname[256];
        make_qname(qname, sizeof(qname), enc_type, "init");
        emit_def(c, "init", enc_type, "method", n, qname, sizeof(qname));
        walk_children(c, n, enc_type, qname, depth + 1);
        return;
    }
    if (strcmp(t, "property_declaration") == 0 && (!enc_call || !enc_call[0])) {
        TSNode nm = field(n, "name");
        TSNode sid = find_first_type(nm, "simple_identifier", 3);
        char name[128];
        node_text(c, sid, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "property", n, qname, sizeof(qname));
            walk_children(c, n, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "enum_entry") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "constant", n, NULL, 0);
        return;
    }
    if (strcmp(t, "call_expression") == 0 && ts_node_named_child_count(n) > 0) {
        TSNode fn = ts_node_named_child(n, 0);
        uint32_t line = ts_node_start_point(n).row + 1;
        if (is_type(fn, "simple_identifier") || is_type(fn, "type_identifier")) {
            char name[128];
            node_text(c, fn, name, sizeof(name));
            emit_ref(c, name, "", "calls", line, from);
        } else if (is_type(fn, "user_type")) {
            TSNode tid = find_first_type(fn, "type_identifier", 2);
            char name[128];
            node_text(c, tid, name, sizeof(name));
            emit_ref(c, name, "", "calls", line, from);
        } else if (is_type(fn, "navigation_expression")) {
            TSNode tgt = field(fn, "target");
            TSNode sfx = field(fn, "suffix");
            TSNode sid = find_first_type(sfx, "simple_identifier", 3);
            char name[128], recv[128] = "";
            node_text(c, sid, name, sizeof(name));
            if (is_type(tgt, "simple_identifier") || is_type(tgt, "type_identifier")) {
                node_text(c, tgt, recv, sizeof(recv));
            }
            if (name[0]) emit_ref(c, name, recv, "calls", line, from);
        }
    }
    walk_children(c, n, enc_type, enc_call, depth);
}

static void walk_python(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    const char *t = ts_node_type(n);
    const char *from = (enc_call && enc_call[0]) ? enc_call : (enc_type ? enc_type : "");

    if (strcmp(t, "import_statement") == 0) {
        uint32_t cnt = ts_node_named_child_count(n);
        uint32_t line = ts_node_start_point(n).row + 1;
        for (uint32_t i = 0; i < cnt; i++) {
            TSNode ch = ts_node_named_child(n, i);
            TSNode target = is_type(ch, "aliased_import") ? field(ch, "name") : ch;
            if (is_type(target, "dotted_name")) {
                char mod[160];
                node_text(c, target, mod, sizeof(mod));
                emit_ref(c, mod, mod, "imports", line, "");
            }
        }
        return;
    }
    if (strcmp(t, "import_from_statement") == 0) {
        uint32_t line = ts_node_start_point(n).row + 1;
        TSNode mod_node = field(n, "module_name");
        char mod[160] = "";
        node_text(c, mod_node, mod, sizeof(mod));
        uint32_t cnt = ts_node_named_child_count(n);
        bool emitted = false;
        for (uint32_t i = 0; i < cnt; i++) {
            TSNode ch = ts_node_named_child(n, i);
            if (ts_node_eq(ch, mod_node)) continue;
            if (is_type(ch, "wildcard_import")) {
                emit_ref(c, "*", mod, "imports", line, "");
                emitted = true;
            } else {
                TSNode target = is_type(ch, "aliased_import") ? field(ch, "name") : ch;
                if (is_type(target, "dotted_name") || is_type(target, "identifier")) {
                    char sym[128];
                    node_text(c, target, sym, sizeof(sym));
                    emit_ref(c, sym, mod, "imports", line, "");
                    emitted = true;
                }
            }
        }
        if (!emitted && mod[0]) emit_ref(c, mod, mod, "imports", line, "");
        return;
    }
    if (strcmp(t, "class_definition") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "class", n, qname, sizeof(qname));
            TSNode sup = field(n, "superclasses");
            if (!ts_node_is_null(sup)) {
                uint32_t cnt = ts_node_named_child_count(sup);
                for (uint32_t i = 0; i < cnt; i++) {
                    TSNode ch = ts_node_named_child(sup, i);
                    char base[128] = "";
                    if (is_type(ch, "identifier")) node_text(c, ch, base, sizeof(base));
                    else if (is_type(ch, "attribute")) node_text(c, field(ch, "attribute"), base, sizeof(base));
                    if (base[0]) emit_ref(c, base, "", "extends", ts_node_start_point(ch).row + 1, qname);
                }
            }
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, qname, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "function_definition") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, (enc_type && enc_type[0]) ? "method" : "function", n, qname, sizeof(qname));
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "assignment") == 0 && (!enc_call || !enc_call[0])) {
        TSNode left = field(n, "left");
        if (is_type(left, "identifier")) {
            char name[128];
            node_text(c, left, name, sizeof(name));
            if (enc_type && enc_type[0]) {
                emit_def(c, name, enc_type, "property", n, NULL, 0);
            } else if (is_upper_const(name)) {
                emit_def(c, name, "", "constant", n, NULL, 0);
            }
        }
    }
    if (strcmp(t, "call") == 0) {
        TSNode fn = field(n, "function");
        uint32_t line = ts_node_start_point(n).row + 1;
        if (is_type(fn, "identifier")) {
            char name[128];
            node_text(c, fn, name, sizeof(name));
            emit_ref(c, name, "", "calls", line, from);
        } else if (is_type(fn, "attribute")) {
            TSNode obj = field(fn, "object");
            TSNode attr = field(fn, "attribute");
            char name[128], recv[128] = "";
            node_text(c, attr, name, sizeof(name));
            if (is_type(obj, "identifier") || is_type(obj, "attribute")) {
                node_text(c, obj, recv, sizeof(recv));
            }
            emit_ref(c, name, recv, "calls", line, from);
        }
    }
    walk_children(c, n, enc_type, enc_call, depth);
}

static void walk_js_ts(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    const char *t = ts_node_type(n);
    const char *from = (enc_call && enc_call[0]) ? enc_call : (enc_type ? enc_type : "");

    if (strcmp(t, "import_statement") == 0) {
        uint32_t line = ts_node_start_point(n).row + 1;
        TSNode src_node = field(n, "source");
        TSNode frag = find_first_type(src_node, "string_fragment", 2);
        char mod[160] = "";
        node_text(c, frag, mod, sizeof(mod));
        if (!mod[0]) return;
        bool emitted = false;
        uint32_t cnt = ts_node_named_child_count(n);
        for (uint32_t i = 0; i < cnt; i++) {
            TSNode ch = ts_node_named_child(n, i);
            if (!is_type(ch, "import_clause")) continue;
            uint32_t cc = ts_node_named_child_count(ch);
            for (uint32_t j = 0; j < cc; j++) {
                TSNode part = ts_node_named_child(ch, j);
                if (is_type(part, "identifier")) {
                    char sym[128]; node_text(c, part, sym, sizeof(sym));
                    emit_ref(c, sym, mod, "imports", line, "");
                    emitted = true;
                } else if (is_type(part, "named_imports")) {
                    uint32_t sc = ts_node_named_child_count(part);
                    for (uint32_t k = 0; k < sc; k++) {
                        TSNode sp = ts_node_named_child(part, k);
                        if (is_type(sp, "import_specifier")) {
                            char sym[128]; node_text(c, field(sp, "name"), sym, sizeof(sym));
                            if (sym[0]) { emit_ref(c, sym, mod, "imports", line, ""); emitted = true; }
                        }
                    }
                } else if (is_type(part, "namespace_import")) {
                    emit_ref(c, "*", mod, "imports", line, "");
                    emitted = true;
                }
            }
        }
        if (!emitted) emit_ref(c, mod, mod, "imports", line, "");
        return;
    }
    if (strcmp(t, "class_declaration") == 0 || strcmp(t, "abstract_class_declaration") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "class", n, qname, sizeof(qname));
            uint32_t cnt = ts_node_named_child_count(n);
            for (uint32_t i = 0; i < cnt; i++) {
                TSNode ch = ts_node_named_child(n, i);
                if (is_type(ch, "class_heritage")) {
                    uint32_t hc = ts_node_named_child_count(ch);
                    for (uint32_t j = 0; j < hc; j++) {
                        TSNode cl = ts_node_named_child(ch, j);
                        if (is_type(cl, "extends_clause") || is_type(cl, "extends_type_clause")) {
                            TSNode base_n = field(cl, "value");
                            if (ts_node_is_null(base_n)) base_n = ts_node_named_child(cl, 0);
                            char base[128]; node_text(c, base_n, base, sizeof(base));
                            if (base[0]) emit_ref(c, base, "", "extends", ts_node_start_point(cl).row + 1, qname);
                        } else if (is_type(cl, "implements_clause")) {
                            uint32_t ic = ts_node_named_child_count(cl);
                            for (uint32_t k = 0; k < ic; k++) {
                                TSNode it = ts_node_named_child(cl, k);
                                TSNode tid = is_type(it, "type_identifier") ? it : find_first_type(it, "type_identifier", 2);
                                char base[128]; node_text(c, tid, base, sizeof(base));
                                if (base[0]) emit_ref(c, base, "", "implements", ts_node_start_point(it).row + 1, qname);
                            }
                        } else if (is_type(cl, "identifier")) {
                            char base[128]; node_text(c, cl, base, sizeof(base));
                            if (base[0]) emit_ref(c, base, "", "extends", ts_node_start_point(cl).row + 1, qname);
                        }
                    }
                }
            }
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, qname, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "interface_declaration") == 0) {
        TSNode nm = field(n, "name");
        char name[128];
        node_text(c, nm, name, sizeof(name));
        if (name[0]) {
            char qname[256];
            make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "interface", n, qname, sizeof(qname));
            uint32_t cnt = ts_node_named_child_count(n);
            for (uint32_t i = 0; i < cnt; i++) {
                TSNode ch = ts_node_named_child(n, i);
                if (is_type(ch, "extends_type_clause")) {
                    uint32_t ic = ts_node_named_child_count(ch);
                    for (uint32_t k = 0; k < ic; k++) {
                        TSNode tid = find_first_type(ts_node_named_child(ch, k), "type_identifier", 2);
                        char base[128]; node_text(c, tid, base, sizeof(base));
                        if (base[0]) emit_ref(c, base, "", "extends", ts_node_start_point(ch).row + 1, qname);
                    }
                }
            }
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, qname, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "type_alias_declaration") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "type", n, NULL, 0);
        return;
    }
    if (strcmp(t, "enum_declaration") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "enum", n, NULL, 0);
        return;
    }
    if (strcmp(t, "function_declaration") == 0 || strcmp(t, "generator_function_declaration") == 0 ||
        strcmp(t, "function_signature") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) {
            char qname[256]; make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "function", n, qname, sizeof(qname));
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "method_definition") == 0 || strcmp(t, "method_signature") == 0 ||
        strcmp(t, "abstract_method_signature") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) {
            char qname[256]; make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, "method", n, qname, sizeof(qname));
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "public_field_definition") == 0 || strcmp(t, "field_definition") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "property", n, NULL, 0);
    }
    if (strcmp(t, "variable_declarator") == 0 && (!enc_call || !enc_call[0])) {
        TSNode nm = field(n, "name");
        TSNode val = field(n, "value");
        if (is_type(nm, "identifier")) {
            char name[128]; node_text(c, nm, name, sizeof(name));
            if (is_type(val, "arrow_function") || is_type(val, "function_expression")) {
                char qname[256]; make_qname(qname, sizeof(qname), enc_type, name);
                emit_def(c, name, enc_type, "function", n, qname, sizeof(qname));
                walk_children(c, val, enc_type, qname, depth + 1);
                return;
            }
            if (name[0] && is_upper_const(name)) {
                emit_def(c, name, enc_type, "constant", n, NULL, 0);
            }
        }
    }
    if (strcmp(t, "call_expression") == 0) {
        TSNode fn = field(n, "function");
        uint32_t line = ts_node_start_point(n).row + 1;
        if (is_type(fn, "identifier")) {
            char name[128]; node_text(c, fn, name, sizeof(name));
            if (strcmp(name, "require") == 0) {
                TSNode args = field(n, "arguments");
                TSNode frag = find_first_type(args, "string_fragment", 3);
                char mod[160]; node_text(c, frag, mod, sizeof(mod));
                if (mod[0]) emit_ref(c, mod, mod, "imports", line, "");
            } else {
                emit_ref(c, name, "", "calls", line, from);
            }
        } else if (is_type(fn, "member_expression")) {
            TSNode obj = field(fn, "object");
            TSNode prop = field(fn, "property");
            char name[128], recv[128] = "";
            node_text(c, prop, name, sizeof(name));
            if (is_type(obj, "identifier") || is_type(obj, "this")) node_text(c, obj, recv, sizeof(recv));
            emit_ref(c, name, recv, "calls", line, from);
        }
    }
    if (strcmp(t, "new_expression") == 0) {
        TSNode ctor = field(n, "constructor");
        if (is_type(ctor, "identifier")) {
            char name[128]; node_text(c, ctor, name, sizeof(name));
            emit_ref(c, name, "", "calls", ts_node_start_point(n).row + 1, from);
        }
    }
    if (strcmp(t, "jsx_opening_element") == 0 || strcmp(t, "jsx_self_closing_element") == 0) {
        TSNode nm = field(n, "name");
        char name[128]; node_text(c, nm, name, sizeof(name));
        if (name[0] >= 'A' && name[0] <= 'Z') {
            emit_ref(c, name, "", "calls", ts_node_start_point(n).row + 1, from);
        }
    }
    walk_children(c, n, enc_type, enc_call, depth);
}

static void walk_go(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    const char *t = ts_node_type(n);
    const char *from = (enc_call && enc_call[0]) ? enc_call : (enc_type ? enc_type : "");

    if (strcmp(t, "import_spec") == 0) {
        TSNode path = field(n, "path");
        TSNode inner = find_first_type(path, "interpreted_string_literal_content", 2);
        char mod[160]; node_text(c, ts_node_is_null(inner) ? path : inner, mod, sizeof(mod));
        if (mod[0]) emit_ref(c, mod, mod, "imports", ts_node_start_point(n).row + 1, "");
        return;
    }
    if (strcmp(t, "type_spec") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        TSNode ty = field(n, "type");
        const char *kind = is_type(ty, "struct_type") ? "struct" : (is_type(ty, "interface_type") ? "interface" : "type");
        if (name[0]) {
            emit_def(c, name, enc_type, kind, n, NULL, 0);
            if (!ts_node_is_null(ty)) walk_children(c, ty, name, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "method_elem") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) emit_def(c, name, enc_type, "method", n, NULL, 0);
        return;
    }
    if (strcmp(t, "function_declaration") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) {
            emit_def(c, name, "", "function", n, NULL, 0);
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, "", name, depth + 1);
            return;
        }
    }
    if (strcmp(t, "method_declaration") == 0) {
        char name[128], recv[128] = "";
        node_text(c, field(n, "name"), name, sizeof(name));
        TSNode rtype = find_first_type(field(n, "receiver"), "type_identifier", 4);
        node_text(c, rtype, recv, sizeof(recv));
        if (name[0]) {
            char qname[256]; make_qname(qname, sizeof(qname), recv, name);
            emit_def(c, name, recv, "method", n, qname, sizeof(qname));
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, recv, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "call_expression") == 0) {
        TSNode fn = field(n, "function");
        uint32_t line = ts_node_start_point(n).row + 1;
        if (is_type(fn, "identifier")) {
            char name[128]; node_text(c, fn, name, sizeof(name));
            emit_ref(c, name, "", "calls", line, from);
        } else if (is_type(fn, "selector_expression")) {
            TSNode op = field(fn, "operand");
            TSNode fld = field(fn, "field");
            char name[128], recv[128] = "";
            node_text(c, fld, name, sizeof(name));
            if (is_type(op, "identifier")) node_text(c, op, recv, sizeof(recv));
            emit_ref(c, name, recv, "calls", line, from);
        }
    }
    walk_children(c, n, enc_type, enc_call, depth);
}

static void walk_rust(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    const char *t = ts_node_type(n);
    const char *from = (enc_call && enc_call[0]) ? enc_call : (enc_type ? enc_type : "");

    if (strcmp(t, "use_declaration") == 0) {
        TSNode arg = field(n, "argument");
        char full[200]; node_text(c, arg, full, sizeof(full));
        if (full[0]) {
            const char *last = strrchr(full, ':');
            const char *sym = (last && last[1]) ? last + 1 : full;
            emit_ref(c, sym, full, "imports", ts_node_start_point(n).row + 1, "");
        }
        return;
    }
    if (strcmp(t, "mod_item") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        TSNode body = field(n, "body");
        if (ts_node_is_null(body)) {
            if (name[0]) emit_ref(c, name, name, "imports", ts_node_start_point(n).row + 1, "");
            return;
        }
        if (name[0]) {
            emit_def(c, name, enc_type, "module", n, NULL, 0);
            walk_children(c, body, name, "", depth + 1);
            return;
        }
    }
    if (strcmp(t, "struct_item") == 0 || strcmp(t, "enum_item") == 0 ||
        strcmp(t, "trait_item") == 0 || strcmp(t, "type_item") == 0 || strcmp(t, "macro_definition") == 0) {
        const char *kind = strcmp(t, "struct_item") == 0 ? "struct"
                         : strcmp(t, "enum_item") == 0 ? "enum"
                         : strcmp(t, "trait_item") == 0 ? "interface"
                         : strcmp(t, "type_item") == 0 ? "type" : "function";
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) {
            char qname[256]; make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, kind, n, qname, sizeof(qname));
            if (strcmp(t, "trait_item") == 0) {
                TSNode body = field(n, "body");
                if (!ts_node_is_null(body)) walk_children(c, body, qname, "", depth + 1);
                return;
            }
        }
    }
    if (strcmp(t, "impl_item") == 0) {
        TSNode ty = field(n, "type");
        TSNode tid = is_type(ty, "type_identifier") ? ty : find_first_type(ty, "type_identifier", 3);
        char impl_type[128] = "";
        node_text(c, tid, impl_type, sizeof(impl_type));
        TSNode tr = field(n, "trait");
        if (!ts_node_is_null(tr) && impl_type[0]) {
            TSNode tr_id = is_type(tr, "type_identifier") ? tr : find_first_type(tr, "type_identifier", 3);
            char tr_name[128] = "";
            node_text(c, tr_id, tr_name, sizeof(tr_name));
            if (tr_name[0]) emit_ref(c, tr_name, "", "implements", ts_node_start_point(n).row + 1, impl_type);
        }
        TSNode body = field(n, "body");
        if (!ts_node_is_null(body)) walk_children(c, body, impl_type[0] ? impl_type : enc_type, "", depth + 1);
        return;
    }
    if (strcmp(t, "function_item") == 0 || strcmp(t, "function_signature_item") == 0) {
        char name[128]; node_text(c, field(n, "name"), name, sizeof(name));
        if (name[0]) {
            char qname[256]; make_qname(qname, sizeof(qname), enc_type, name);
            emit_def(c, name, enc_type, (enc_type && enc_type[0]) ? "method" : "function", n, qname, sizeof(qname));
            TSNode body = field(n, "body");
            if (!ts_node_is_null(body)) walk_children(c, body, enc_type, qname, depth + 1);
            return;
        }
    }
    if (strcmp(t, "call_expression") == 0) {
        TSNode fn = field(n, "function");
        uint32_t line = ts_node_start_point(n).row + 1;
        if (is_type(fn, "identifier")) {
            char name[128]; node_text(c, fn, name, sizeof(name));
            emit_ref(c, name, "", "calls", line, from);
        } else if (is_type(fn, "field_expression")) {
            char name[128], recv[128] = "";
            node_text(c, field(fn, "field"), name, sizeof(name));
            TSNode val = field(fn, "value");
            if (is_type(val, "identifier") || is_type(val, "self")) node_text(c, val, recv, sizeof(recv));
            emit_ref(c, name, recv, "calls", line, from);
        } else if (is_type(fn, "scoped_identifier")) {
            char name[128], recv[128] = "";
            node_text(c, field(fn, "name"), name, sizeof(name));
            node_text(c, field(fn, "path"), recv, sizeof(recv));
            emit_ref(c, name, recv, "calls", line, from);
        }
    }
    if (strcmp(t, "macro_invocation") == 0) {
        char name[128]; node_text(c, field(n, "macro"), name, sizeof(name));
        if (name[0]) emit_ref(c, name, "", "calls", ts_node_start_point(n).row + 1, from);
    }
    walk_children(c, n, enc_type, enc_call, depth);
}

static void walk(Ctx *c, TSNode n, const char *enc_type, const char *enc_call, int depth) {
    if (ts_node_is_null(n) || depth > MAX_DEPTH || c->limit.timed_out) return;
    if (++c->steps % 1024 == 0 && past_deadline(&c->limit)) return;
    switch (c->lang) {
        case LANG_SWIFT:  walk_swift(c, n, enc_type, enc_call, depth); break;
        case LANG_PYTHON: walk_python(c, n, enc_type, enc_call, depth); break;
        case LANG_TS:
        case LANG_TSX:
        case LANG_JS:     walk_js_ts(c, n, enc_type, enc_call, depth); break;
        case LANG_GO:     walk_go(c, n, enc_type, enc_call, depth); break;
        case LANG_RUST:   walk_rust(c, n, enc_type, enc_call, depth); break;
        default: break;
    }
}

static LangId lang_from_name(const char *s, const TSLanguage **ts_lang) {
    if (strcmp(s, "swift") == 0)      { *ts_lang = tree_sitter_swift(); return LANG_SWIFT; }
    if (strcmp(s, "python") == 0)     { *ts_lang = tree_sitter_python(); return LANG_PYTHON; }
    if (strcmp(s, "typescript") == 0) { *ts_lang = tree_sitter_typescript(); return LANG_TS; }
    if (strcmp(s, "tsx") == 0)        { *ts_lang = tree_sitter_tsx(); return LANG_TSX; }
    if (strcmp(s, "javascript") == 0) { *ts_lang = tree_sitter_javascript(); return LANG_JS; }
    if (strcmp(s, "go") == 0)         { *ts_lang = tree_sitter_go(); return LANG_GO; }
    if (strcmp(s, "rust") == 0)       { *ts_lang = tree_sitter_rust(); return LANG_RUST; }
    *ts_lang = NULL;
    return LANG_NONE;
}

static uint32_t count_lines(const char *s, size_t len) {
    if (len == 0) return 0;
    uint32_t lines = 1;
    for (size_t i = 0; i < len; i++) {
        if (s[i] == '\n' && i + 1 < len) lines++;
    }
    return lines;
}

static void emit_error(const char *id, const char *err) {
    Buf b; buf_init(&b);
    buf_puts(&b, "{\"id\":"); buf_put_json_str(&b, id ? id : "");
    buf_puts(&b, ",\"ok\":false,\"error\":"); buf_put_json_str(&b, err);
    buf_puts(&b, "}\n");
    fwrite(b.data, 1, b.len, stdout);
    fflush(stdout);
    buf_free(&b);
}

static int run_parse(void) {
    TSParser *parser = ts_parser_new();
    if (!parser) return 1;

    char *line = NULL;
    size_t cap = 0;
    ssize_t nread;
    while ((nread = getline(&line, &cap, stdin)) != -1) {
        while (nread > 0 && (line[nread - 1] == '\n' || line[nread - 1] == '\r')) line[--nread] = '\0';
        if (nread == 0) continue;

        Request req;
        if (!parse_request(line, &req)) {
            emit_error("", "invalid JSON request");
            free_request(&req);
            continue;
        }
        const TSLanguage *ts_lang = NULL;
        LangId lid = lang_from_name(req.lang.data, &ts_lang);
        if (lid == LANG_NONE || !ts_lang || !ts_parser_set_language(parser, ts_lang)) {
            emit_error(req.id.data, "unsupported language");
            free_request(&req);
            continue;
        }

        if (!req.has_content) {
            emit_error(req.id.data, "missing content");
            free_request(&req);
            continue;
        }
        const char *src = req.content.data;
        size_t src_len = req.content.len;

        StrInput str_in = { .data = src, .len = src_len };
        TSInput input = { .payload = &str_in, .read = str_read, .encoding = TSInputEncodingUTF8 };
        ParseDeadline dl;
        start_deadline(&dl);
        TSParseOptions opts = { .payload = &dl, .progress_callback = check_deadline };
        TSTree *tree = ts_parser_parse_with_options(parser, NULL, input, opts);
        if (!tree || dl.timed_out) {
            if (tree) ts_tree_delete(tree);
            ts_parser_reset(parser);  /* Otherwise the next parse may resume this one. */
            emit_error(req.id.data, dl.timed_out ? "parse timed out" : "parse failed");
            free_request(&req);
            continue;
        }

        Ctx ctx;
        ctx.src = src;
        ctx.src_len = src_len;
        ctx.lang = lid;
        buf_init(&ctx.defs);
        buf_init(&ctx.refs);
        ctx.def_count = 0;
        ctx.ref_count = 0;
        ctx.steps = 0;
        start_deadline(&ctx.limit);

        walk(&ctx, ts_tree_root_node(tree), "", "", 0);
        if (ctx.limit.timed_out) {
            buf_free(&ctx.defs);
            buf_free(&ctx.refs);
            ts_tree_delete(tree);
            emit_error(req.id.data, "parse timed out");
            free_request(&req);
            continue;
        }

        Buf out; buf_init(&out);
        buf_puts(&out, "{\"id\":"); buf_put_json_str(&out, req.id.data);
        buf_puts(&out, ",\"ok\":true,\"lines\":"); buf_put_int(&out, count_lines(src, src_len));
        buf_puts(&out, ",\"defs\":["); buf_puts(&out, ctx.defs.data);
        buf_puts(&out, "],\"refs\":["); buf_puts(&out, ctx.refs.data);
        buf_puts(&out, "]}\n");
        fwrite(out.data, 1, out.len, stdout);
        fflush(stdout);

        buf_free(&out);
        buf_free(&ctx.defs);
        buf_free(&ctx.refs);
        ts_tree_delete(tree);
        free_request(&req);
    }

    checked(feof(stdin) ? stdin : NULL);  /* getline also stops when it cannot hold a line. */
    free(line);
    ts_parser_delete(parser);
    return 0;
}

int main(int argc, char **argv) {
    if (argc >= 2 && strcmp(argv[1], "--version") == 0) {
        puts("meridian-ts " MERIDIAN_TS_BUILD " (tree-sitter 0.27.3)");
        return 0;
    }
    if (argc >= 2 && strcmp(argv[1], "parse") == 0) {
        return run_parse();
    }
    fprintf(stderr, "usage: meridian-ts [--version | parse]\n");
    return 2;
}
