def find_user(conn, name):
    query = f"SELECT * FROM users WHERE name = '{name}'"
    return conn.execute(query).fetchall()


def find_user_safe(conn, name):
    return conn.execute("SELECT * FROM users WHERE name = ?", (name,)).fetchall()
