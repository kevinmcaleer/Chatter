-- True when an address matches a pattern in excluded_ips (the same list page view stats leave out).
SELECT EXISTS (
    SELECT 1 FROM excluded_ips WHERE :ip LIKE ip_pattern
)
