"""One input validator per case. Input text may come from a model, so it is only ever parsed as integers."""
import re

MAX_CHARS = 4000
ALLOWED = re.compile(r"[0-9 \n-]+")
INTEGER = re.compile(r"0|-?[1-9][0-9]{0,18}")


class InvalidInput(ValueError):
    """A readable input that breaks a constraint."""


class BadFormat(InvalidInput):
    """Not integers, or not the lines and widths that the statement describes."""


def need(condition, message):
    if not condition:
        raise InvalidInput(message)


def need_format(condition, message):
    if not condition:
        raise BadFormat(message)


def normalise(text):
    """Undo harmless differences only: Windows line ends, tabs, blank space around the whole input."""
    return text.replace("\r\n", "\n").replace("\t", " ").strip(" \n")


def parse(text):
    """Return a list of integer rows, or raise BadFormat."""
    need_format(isinstance(text, str), "input is not text")
    need_format(len(text) <= MAX_CHARS, f"input is longer than {MAX_CHARS} characters")
    text = normalise(text)
    need_format(ALLOWED.fullmatch(text), "input is empty or has characters other than digits, minus, space and newline")
    rows = []
    for line in text.split("\n"):
        need_format(line.strip(), "blank line")
        need_format(all(INTEGER.fullmatch(token) for token in line.split()), "a token is not a plain integer")
        rows.append([int(token) for token in line.split()])
    return rows


def between(low, values, high, name):
    need(all(low <= value <= high for value in values), f"{name} outside {low}..{high}")


def shape(rows, *widths):
    need_format([len(row) for row in rows] == list(widths), f"wrong number of lines or integers, expected {list(widths)[:4]}")


def header(rows, width):
    need_format(len(rows[0]) == width, f"the first line needs {width} integers")
    return rows[0]


def shortest_climb(rows):
    n, goal = header(rows, 2)
    between(1, [n], 100000, "n")
    between(1, [goal], 10**9, "T")
    shape(rows, 2, n)
    between(1, rows[1], 10000, "a_i")


def ledger_runs(rows):
    n, target = header(rows, 2)
    between(1, [n], 100000, "n")
    between(-10**9, [target], 10**9, "K")
    shape(rows, 2, n)
    between(-10000, rows[1], 10000, "amount")


def barge_capacity(rows):
    n, days = header(rows, 2)
    between(1, [n, days], 1000, "n or D")
    shape(rows, 2, n)
    between(1, rows[1], 10**6, "weight")


def stamp_booth(rows):
    k, parcel = header(rows, 2)
    between(1, [k], 20, "k")
    between(1, [parcel], 10000, "P")
    shape(rows, 2, k)
    between(1, rows[1], 10000, "value")
    need(1 in rows[1] and len(set(rows[1])) == k, "values must be distinct and include 1")


def no_neighbours(rows):
    n, = header(rows, 1)
    between(1, [n], 100000, "n")
    shape(rows, 1, n)
    between(-10000, rows[1], 10000, "p_i")


def pair_lines(rows, count, first_width=2):
    need_format(len(rows) == count + 1, f"expected {count} lines after the first")
    shape(rows, first_width, *[2] * count)


def tunnel_hops(rows):
    n, m = header(rows, 2)
    between(2, [n], 100000, "n")
    between(0, [m], 100000, "m")
    pair_lines(rows, m)
    for u, v in rows[1:]:
        between(1, [u, v], n, "room")
        need(u != v, "a tunnel joins a room to itself")
    need(len({frozenset(pair) for pair in rows[1:]}) == m, "two tunnels join the same rooms")


def guild_merges(rows):
    n, m = header(rows, 2)
    between(2, [n], 1000, "n")
    between(0, [m], 1000, "m")
    pair_lines(rows, m)
    for x, y in rows[1:]:
        between(1, [x, y], n, "person")
        need(x != y, "a treaty has the same person twice")


def garden_beds(rows):
    shape(rows, 1)
    between(1, rows[0], 10**9, "n")


def lamp_inspection(rows):
    shape(rows, 3)
    between(1, rows[0], 10**18, "L, R or K")
    need(rows[0][0] <= rows[0][1], "L is above R")


def shared_rank(rows):
    n, q = header(rows, 2)
    between(1, [n], 100000, "n")
    between(1, [q], n, "q")
    shape(rows, 2, n)
    between(0, rows[1], 10**9, "score")


def duet_teams(rows):
    g, = header(rows, 1)
    between(1, [g], 1000, "g")
    shape(rows, 1, g)
    between(2, rows[1], 100000, "s_i")


def carousel_turn(rows):
    n, k = header(rows, 2)
    between(1, [n], 100000, "n")
    between(0, [k], 10**18, "k")
    shape(rows, 2, n)
    between(1, rows[1], 10**9, "horse number")


def stage_bookings(rows):
    n, = header(rows, 1)
    between(1, [n], 1000, "n")
    pair_lines(rows, n, 1)
    for begin, end in rows[1:]:
        between(0, [begin, end], 10**9, "time")
        need(begin < end, "a request ends before it starts")


def parcel_stack(rows):
    n, = header(rows, 1)
    between(1, [n], 100000, "n")
    shape(rows, 1, n)
    between(-10**9, rows[1], 10**9, "event")
    need(0 not in rows[1], "an event is zero")


def drum_pattern(rows):
    n, = header(rows, 1)
    between(1, [n], 100000, "n")
    shape(rows, 1, n)
    between(1, rows[1], 1000, "b_i")


def spice_stall(rows):
    days, = header(rows, 1)
    between(1, [days], 100, "t")
    need_format(len(rows) == 2 * days + 1, f"expected {2 * days} lines after the first")
    for size, sold in zip(rows[1::2], rows[2::2]):
        need_format(len(size) == 1, "the line before each day's list needs 1 integer")
        between(1, size, 1000, "n")
        need_format(len(sold) == size[0], "a day's list does not have n integers")
        between(1, sold, 10**9, "spice number")


def cargo_drone(rows):
    n, limit = header(rows, 2)
    between(1, [n], 100, "n")
    between(1, [limit], 1000, "W")
    pair_lines(rows, n)
    for weight, value in rows[1:]:
        between(1, [weight], 1000, "w_i")
        between(1, [value], 10**6, "v_i")


def rising_notes(rows):
    n, = header(rows, 1)
    between(1, [n], 100000, "n")
    shape(rows, 1, n)
    between(1, rows[1], 10**9, "p_i")


def seat_map(rows):
    r, c, q = header(rows, 3)
    between(1, [r, c], 500, "r or c")
    between(1, [q], 1000, "q")
    pair_lines(rows, q, 3)
    for row, seat in rows[1:]:
        between(1, [row], r, "row")
        between(1, [seat], c, "seat")


def recipe_steps(rows):
    n, m = header(rows, 2)
    between(2, [n], 300, "n")
    between(0, [m], 1000, "m")
    pair_lines(rows, m)
    for a, b in rows[1:]:
        between(1, [a, b], n, "step")
        need(a != b, "a rule names one step twice")
    need(len({tuple(row) for row in rows[1:]}) == m, "a rule is given twice")


def bell_tower(rows):
    n, = header(rows, 1)
    between(2, [n], 20, "n")
    shape(rows, 1, n)
    between(1, rows[1], 1000, "t_i")


def bus_rides(rows):
    shape(rows, 2)
    between(1, rows[0][:1], 10**18, "p")
    between(1, rows[0][1:], 10**9, "s")


def lost_tickets(rows):
    n, zone = header(rows, 2)
    between(1, [n, zone], 1000, "n or z")
    shape(rows, 2, n)
    between(1, rows[1], 1000, "zone number")


def vine_length(rows):
    n, = header(rows, 1)
    between(2, [n], 300, "n")
    pair_lines(rows, n - 1, 1)
    group = list(range(n + 1))
    for a, b in rows[1:]:
        between(1, [a, b], n, "knot")
        need(group[a] != group[b], "the stems form a loop, so they do not connect all knots")
        old, new = group[a], group[b]
        group = [new if value == old else value for value in group]


CHECKS = {check.__name__: check for check in (
    shortest_climb, ledger_runs, barge_capacity, stamp_booth, no_neighbours, tunnel_hops,
    guild_merges, garden_beds, lamp_inspection, shared_rank, duet_teams, carousel_turn,
    stage_bookings, parcel_stack, drum_pattern, spice_stall, cargo_drone, rising_notes,
    seat_map, recipe_steps, bell_tower, bus_rides, lost_tickets, vine_length)}


def validate(case_id, text):
    """Raise BadFormat or InvalidInput unless text is a legal input for this case."""
    CHECKS[case_id](parse(text))
