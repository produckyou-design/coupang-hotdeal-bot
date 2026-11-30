CREATE TABLE IF NOT EXISTS category_subscriptions (
  chat_id TEXT NOT NULL,
  category TEXT NOT NULL,
  since TEXT NOT NULL,
  PRIMARY KEY(category, chat_id)
);
CREATE TABLE IF NOT EXISTS category_deliveries (
  id INTEGER PRIMARY KEY,
  chat_id TEXT NOT NULL,
  category TEXT NOT NULL,
  event_key TEXT NOT NULL,
  payload TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'ready',
  available_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  UNIQUE(chat_id, event_key)
);
CREATE INDEX IF NOT EXISTS category_ready ON category_deliveries(state, available_at, id);
