def pages(items, size):
    count = len(items) // size
    return [items[i * size : (i + 1) * size] for i in range(count)]
