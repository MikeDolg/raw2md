# Loads and fields

The section holds the legitimate form of shapes that a layout model can box
apart: tagged equations, a keyed table, and a bold lead that opens a
paragraph. A repair must leave each of them as it is.

## Tagged equations

The load on the frame follows from the balance of forces:

$$F = m a \tag{1}$$

The stress follows from the load and the section area:

$$\sigma = \frac{F}{A} \tag{2}$$

where $A$ is the area and $F$ is the load.

A number set between two blocks may belong to either, so it stays:

$$z = x + y$$

(3)

$$w = x - y$$

A condition that the equation itself closes stays inside it:

$$x = \begin{cases} 1, & t > 0, \\ 0, & t \le 0. \end{cases}$$

The load grows with the square of the displacement:

$$y = x^2 + 1$$

## Keyed table

| Grade | Load, kN | Mass, kg |
|-------|----------|----------|
| A1    | 12       | 40       |
| B2    | 18       | 55       |
| C3    | 24       | 70       |

The next paragraph is plain prose, with three words that are not a row.

## Bold leads

**Abstract.** The report measures the load on a frame under ten cycles and
compares the result with the order sheet.

**Keywords:** frame, load, seal.

A closing paragraph states that each lead above is a short label on a line of
its own text, and that the text after it is not a separate field.
