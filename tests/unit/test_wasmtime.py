import unittest

from wasmtime import (
    FuncType,
    Instance,
    Linker,
    Module,
    Store,
    ValType,
    Config,
    Engine,
    Trap,
)

class WasmtimeSmokeTests(unittest.TestCase):
    def test_wasm_uses_explicit_host_capability(self):
        store = Store()

        module = Module(
            store.engine,
            """
            (module
                (import "odessus" "capability_value"
                    (func $capability_value (result i32))
                )

                (func (export "run") (result i32)
                    call $capability_value
                )
            )
            """,
        )

        linker = Linker(store.engine)
        linker.define_func(
            "odessus",
            "capability_value",
            FuncType([], [ValType.i32()]),
            lambda: 7,
        )

        instance = linker.instantiate(store, module)
        run = instance.exports(store)["run"]

        self.assertEqual(run(store), 7)


    def test_fuel_limit_stops_infinite_loop(self):
        config = Config()
        config.consume_fuel = True

        engine = Engine(config)
        store = Store(engine)
        store.set_fuel(100)

        module = Module(
            engine,
            """
            (module
                (func (export "spin")
                    (loop
                        br 0
                    )
                )
            )
            """,
        )

        instance = Instance(store, module, [])
        spin = instance.exports(store)["spin"]

        with self.assertRaises(Trap) as error:
            spin(store)

        self.assertIn("fuel", str(error.exception).lower())


    def test_wasmtime_executes_wasm_module(self):
        store = Store()

        module = Module(
            store.engine,
            """
            (module
                (func (export "answer") (result i32)
                    i32.const 42
                )
            )
            """,
        )

        instance = Instance(store, module, [])
        answer = instance.exports(store)["answer"]

        self.assertEqual(answer(store), 42)


if __name__ == "__main__":
    unittest.main()
