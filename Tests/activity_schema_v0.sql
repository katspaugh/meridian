-- activity.sqlite as database() created it at 236dc56, before PRAGMA user_version was used.
-- Made by scripts/probes/activity_schema_v0.py. Version 1 of Sources/activity_schema.py is exactly this.
CREATE TABLE activity (id TEXT PRIMARY KEY, session TEXT, state TEXT, detail TEXT, transcript TEXT);
CREATE TABLE workstream_terminals (id TEXT PRIMARY KEY, stream TEXT NOT NULL, provider TEXT NOT NULL, title TEXT NOT NULL);
CREATE TABLE closed_terminals (id TEXT PRIMARY KEY);
CREATE TABLE codex_children (stream TEXT, id TEXT, title TEXT, role TEXT, state TEXT, PRIMARY KEY(stream,id));
CREATE TABLE current_blockers (stream TEXT, task TEXT, title TEXT, reason TEXT, action TEXT,
        prerequisites TEXT, seen REAL, PRIMARY KEY(stream,task));
CREATE TABLE agent_errors (id TEXT PRIMARY KEY, detail TEXT NOT NULL);
CREATE TABLE links (stream TEXT, identity TEXT, kind TEXT, label TEXT, url TEXT, PRIMARY KEY(stream,identity));
CREATE TABLE link_index (stream TEXT, path TEXT, offset INTEGER, pending TEXT, PRIMARY KEY(stream,path));
CREATE TABLE linear_primary
               (stream TEXT PRIMARY KEY, current TEXT NOT NULL, baseline TEXT NOT NULL);
CREATE TABLE linear_stopped_questions
               (ask INTEGER PRIMARY KEY, session TEXT, detail TEXT);
CREATE TABLE linear_handoffs
               (stream TEXT PRIMARY KEY, anchor TEXT NOT NULL);
CREATE TABLE linear_questions
               (ask INTEGER PRIMARY KEY, comment TEXT NOT NULL, url TEXT, reply TEXT,
                received REAL, session TEXT, pending INTEGER NOT NULL DEFAULT 0);
CREATE TABLE agent_sessions
               (stream TEXT, session TEXT, transcript TEXT, PRIMARY KEY(stream,session));
CREATE TABLE agents
               (stream TEXT, session TEXT, agent TEXT, role TEXT, state TEXT, path TEXT, result TEXT,
                PRIMARY KEY(stream,session,agent));
CREATE TABLE pipeline_runs (stream TEXT PRIMARY KEY, run TEXT NOT NULL);
CREATE TABLE pipeline_docs
               (stream TEXT, path TEXT, kind TEXT, title TEXT, mtime REAL, PRIMARY KEY(stream,path));
CREATE TABLE pipeline_scans (stream TEXT PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE pipeline_closed (stream TEXT PRIMARY KEY);
CREATE TABLE workstream_reviews (
        id INTEGER PRIMARY KEY, stream TEXT NOT NULL, owner TEXT NOT NULL, session TEXT,
        revision TEXT NOT NULL, packet TEXT NOT NULL, rules TEXT NOT NULL, created REAL NOT NULL,
        delivered INTEGER DEFAULT 0, implementer_provider TEXT, implementer_model TEXT);
CREATE TABLE workstream_reviewers (
        terminal TEXT PRIMARY KEY, review INTEGER NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
        status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', attempts INTEGER NOT NULL DEFAULT 0,
        UNIQUE(review,provider));
CREATE TABLE blocker_history (stream TEXT, task TEXT, reason TEXT, action TEXT,
        first_seen REAL, last_seen REAL, PRIMARY KEY(stream,task,reason));
CREATE TABLE retro_proposals (id INTEGER PRIMARY KEY, kind TEXT, project TEXT,
        text TEXT, rationale TEXT, evidence TEXT, base TEXT, status TEXT DEFAULT 'pending', created REAL, triggers TEXT);
CREATE TABLE retro_assessed (review INTEGER PRIMARY KEY, time REAL);
CREATE TABLE manager_comments
        (id TEXT PRIMARY KEY, payload TEXT NOT NULL, plan TEXT, done INTEGER NOT NULL DEFAULT 0);
CREATE TABLE manager_comment_asks
        (comment TEXT PRIMARY KEY NOT NULL, ask INTEGER NOT NULL UNIQUE);
CREATE TABLE manager_comment_attempts
        (comment TEXT PRIMARY KEY, attempted REAL NOT NULL, reason TEXT);
CREATE TABLE review_requests
        (url TEXT PRIMARY KEY, repo TEXT NOT NULL, stream TEXT NOT NULL DEFAULT '', requested TEXT NOT NULL,
         active INTEGER NOT NULL, owned INTEGER NOT NULL DEFAULT 0, closed INTEGER NOT NULL DEFAULT 0, prompt TEXT);
CREATE TABLE review_streams (stream TEXT PRIMARY KEY);
CREATE TABLE manager_events (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL,
               stream TEXT, terminal TEXT, trigger TEXT, verdict TEXT, summary TEXT, detail TEXT, seen INTEGER DEFAULT 0);
CREATE TABLE manager_asks (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL,
               stream TEXT, terminal TEXT, summary TEXT, options TEXT, recommendation TEXT, status TEXT DEFAULT 'open');
CREATE TABLE manager_approvals
               (terminal TEXT, fingerprint TEXT, expires REAL, PRIMARY KEY(terminal, fingerprint));
CREATE TABLE manager_consults (time REAL, terminal TEXT);
CREATE TABLE manager_terminals (terminal TEXT PRIMARY KEY, nudges INTEGER DEFAULT 0,
               user_prompt_time REAL, tell_text TEXT, tell_time REAL);
CREATE TABLE manager_chat (id INTEGER PRIMARY KEY AUTOINCREMENT, time REAL, role TEXT, text TEXT);
CREATE TABLE deleted_bots (id TEXT PRIMARY KEY);
CREATE TABLE manager_settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE manager_messages (id INTEGER PRIMARY KEY AUTOINCREMENT,
        stream TEXT, kind TEXT, time REAL, revision INTEGER DEFAULT 1, hidden INTEGER DEFAULT 0,
        seen INTEGER DEFAULT 0, body TEXT, UNIQUE(stream,kind));
CREATE TABLE manager_prompts (id INTEGER PRIMARY KEY AUTOINCREMENT,
        project TEXT, terminal TEXT, time REAL, text TEXT);
CREATE TABLE manager_ask_bots (id INTEGER PRIMARY KEY, bot TEXT NOT NULL);
CREATE TABLE manager_ask_reads (id INTEGER PRIMARY KEY);
CREATE TABLE manager_tools
        (terminal TEXT PRIMARY KEY, session TEXT, phrase TEXT, started REAL);
CREATE TABLE pr_merges (stream TEXT, url TEXT, author TEXT, merged_at REAL,
                  PRIMARY KEY(stream,url));
CREATE TABLE substream_events (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL);
CREATE TABLE substream_messages (id INTEGER PRIMARY KEY, parent TEXT NOT NULL,
               stream TEXT NOT NULL, text TEXT NOT NULL, created REAL NOT NULL, delivered REAL);
CREATE TABLE substream_reported (key TEXT PRIMARY KEY);
CREATE TABLE substream_briefs (stream TEXT PRIMARY KEY, prompt TEXT NOT NULL);
CREATE TABLE substream_links (stream TEXT PRIMARY KEY, parent TEXT NOT NULL,
               epic TEXT NOT NULL, terminal TEXT NOT NULL, title TEXT NOT NULL);
CREATE TABLE agy_terminals (id TEXT PRIMARY KEY, launch TEXT NOT NULL, pid INTEGER, turns INTEGER NOT NULL DEFAULT 0, folder TEXT, started REAL, parked TEXT);
CREATE TABLE scoped_rule_uses (terminal TEXT, session TEXT, rule TEXT, text TEXT,
        time REAL, PRIMARY KEY(terminal,session,rule));
CREATE TABLE checkpoints (stream TEXT, seq INTEGER, tree TEXT NOT NULL,
               head TEXT NOT NULL, kind TEXT NOT NULL, summary TEXT NOT NULL, created REAL NOT NULL,
               PRIMARY KEY(stream,seq));
CREATE TABLE checkpoint_positions (stream TEXT PRIMARY KEY, seq INTEGER NOT NULL);
