# Simulate and plot a numeric check in ADS 2024

This project-authored example uses the same independently specified circuit as the repository's
engineering check: a 100-ohm series resistor between two 50-ohm ports. Its expected transmission
is 2 × 50 / (2 × 50 + 100) = 0.5. Two frequency samples are enough to check this frequency-independent
network. ADS 2024 includes the public simulation toolbox in its SDK, but this installation's
manual index does not contain its API page. The validation gate probes that module in the
2024 interpreter and labels it SDK-ONLY; it never substitutes a newer manual. The example allocates its own workspace and output directory and refuses an occupied session.

```python
from pathlib import Path
from tempfile import mkdtemp

import keysight.ads.de as de
import keysight.ads.de.experimental_uu.db as db
import keysight.ads.dataset as dataset
from keysight.edatoolbox.ads import CircuitSimulator

if de.workspace_is_open():
    raise RuntimeError("Use a new local session for this circuit check")

scratch = Path(mkdtemp(prefix="adsmcp-series-check-"))
workspace = de.create_workspace(str(scratch / "series_check_wrk"))
workspace.open()
try:
    library_path = Path(workspace.path) / "series_check_lib"
    de.create_new_library("series_check_lib", library_path)
    workspace.add_library("series_check_lib", library_path, de.LibraryMode.SHARED)
    library = workspace.open_library("series_check_lib", library_path, de.LibraryMode.SHARED)
    library.setup_schematic_tech()
    circuit = db.create_schematic("series_check_lib:series_check:schematic")
    resistor = circuit.add_instance("ads_rflib:R:symbol", (0, 0), name="SERIES_R")
    resistor.parameters["R"].value = "100 Ohm"
    for number, location in ((1, (-1, 0)), (2, (2, 0))):
        port = circuit.add_instance("ads_simulation:TermG:symbol", location, name=f"PORT_{number}")
        port.parameters["Num"].value = str(number)
        port.parameters["Z"].value = "50 Ohm"
    for endpoints in ([(-1, 0), (0, 0)], [(1, 0), (2, 0)]):
        circuit.add_wire(endpoints)
    controller = circuit.add_instance("ads_simulation:S_Param:symbol", (0, 2), name="CHECK_SP")
    for parameter, value in {"Start": "1 GHz", "Stop": "2 GHz", "Step": "1 GHz"}.items():
        controller.parameters[parameter].value = value
    circuit.save_design()
    netlist_text = circuit.generate_netlist()

    output = scratch / "simulation"
    output.mkdir()
    CircuitSimulator().run_netlist(netlist_text, output_dir=str(output),
                                   netlist_file=str(output / "series_check.ckt"))
    datasets = list(output.glob("*.ds"))
    assert len(datasets) == 1, datasets
    with dataset.open(datasets[0]) as results:
        frame = results["CHECK_SP.SP"].to_dataframe().reset_index()
        transmission = [complex(value) for value in frame["S[2,1]"]]
        assert len(transmission) == 2, transmission
        assert max(abs(value - 0.5) for value in transmission) < 1e-6, transmission

    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    figure, axes = plt.subplots()
    axes.plot(frame["freq"] / 1e9, [abs(value) for value in transmission], marker="o")
    axes.set(xlabel="Frequency (GHz)", ylabel="Magnitude of S21", ylim=(0, 1))
    plot_path = output / "series_check.png"
    figure.savefig(plot_path)
    plt.close(figure)
    assert plot_path.stat().st_size > 0
    print({"samples": len(transmission), "expected_s21": 0.5, "plot": str(plot_path)})
finally:
    de.close_workspace()
```

The numeric assertion tests the netlist and simulation result. The PNG checks plotting separately;
a picture alone is not a circuit acceptance test. The dataset name is discovered in the new output
directory instead of relying on a toolbox-specific naming option. A context manager releases the
dataset before cleanup. The scratch directory is left intact for inspection.

This recipe is specific to the ADS 2024 experimental user-unit API. Later kernels receive their
own verified source at the same guide path. This does not establish HB, EM, Nexus, Windows GUI or arbitrary-circuit coverage.
Related: `docs:getting-started/first-script`, `docs:simulation/results`, and
`docs:troubleshooting/simulation-errors`.
