from ortools.routing.python import routing as routing_api

locations = ["warehouse", "A", "B", "C"]

distance_matrix = [
    [0, 10, 15, 20],
    [10, 0, 35, 25],
    [15, 35, 0, 30],
    [20, 25, 30, 0]
]

manager = routing_api.IndexManager(4, 1, [0], [0])
model = routing_api.Model(manager)

print("Manager and model created successfully!")
print(dir(model))