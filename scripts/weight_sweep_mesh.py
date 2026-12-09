"""Transfer a free-speed Radau solution and its physical problem to a finer mesh."""

from pathlib import Path

import numpy as np
from scipy.io import loadmat, savemat

from run_speed_matched import replace_once


RADAU = np.array([(4 - np.sqrt(6)) / 10, (4 + np.sqrt(6)) / 10, 1.0])
STATE_NODES = np.r_[0.0, RADAU]
STATE_ROWS = {"q": 37, "qdot": 37, "act": 92, "FTtilde": 92, "armActs": 14}
CONTROL_ROWS = {"uAcc": 37, "uActdot": 92, "dFTtilde": 92, "armExcts": 14, "uReserves": 2}


def phase_nodes(n, nodes):
    return ((np.arange(n)[:, None] + nodes) / n).ravel()


def interpolate_intervals(values, nodes, old_n, new_n):
    """Evaluate each source interval's Lagrange polynomial at the new nodes.

    At a shared boundary the first node of a new interval uses the right
    limit. Its predecessor's last node uses the left limit, including for
    controls that can jump across an interval boundary.
    """
    numerator = np.arange(new_n) * old_n
    start_cell, remainder = np.divmod(numerator, new_n)
    phase = (remainder[:, None] + old_n * nodes) / new_n
    cells = start_cell[:, None] + np.floor(phase).astype(int)
    local_phase = phase - np.floor(phase)

    # Integer arithmetic identifies a shared right endpoint exactly.
    end_numerator = numerator + old_n
    cells[:, -1] = (end_numerator - 1) // new_n
    local_phase[:, -1] = (end_numerator - cells[:, -1] * new_n) / new_n

    source = values.reshape(values.shape[0], old_n, len(nodes))
    result = np.zeros((values.shape[0], new_n, len(nodes)))
    for j, node in enumerate(nodes):
        basis = np.ones_like(local_phase)
        for k, other in enumerate(nodes):
            if k != j:
                basis *= (local_phase - other) / (node - other)
        result += source[:, cells, j] * basis
    return result.reshape(values.shape[0], -1)


def transfer_fields(variables, old_n, new_n):
    transferred = {"totalTime": variables.totalTime}
    for name, rows in STATE_ROWS.items():
        states = getattr(variables, name)
        if states.shape != (rows, 4 * old_n) or not np.isfinite(states).all():
            raise ValueError(f"Invalid {name} states for mesh {old_n}")
        values = interpolate_intervals(states, STATE_NODES, old_n, new_n)
        np.testing.assert_array_equal(values[:, [0, -1]], states[:, [0, -1]])
        transferred[name] = values
    for name, rows in CONTROL_ROWS.items():
        controls = getattr(variables, name)
        if controls.shape != (rows, 3 * old_n + 1) or not np.isfinite(controls).all():
            raise ValueError(f"Invalid {name} controls for mesh {old_n}")
        values = interpolate_intervals(controls[:, 1:], RADAU, old_n, new_n)
        # The solver stores the first control extrapolated from the first
        # interval's three Radau points. Its warm start reads columns 2:end.
        coefficients = [np.prod(-np.delete(RADAU, i) / (node - np.delete(RADAU, i)))
                        for i, node in enumerate(RADAU)]
        initial = values[:, :3] @ coefficients
        np.testing.assert_allclose(initial, controls[:, 0], rtol=1e-11, atol=1e-10)
        np.testing.assert_array_equal(values[:, -1], controls[:, -1])
        transferred[name] = np.column_stack((initial, values))
    return transferred


def prepare_mesh_seed(source_mat: Path, output_mat: Path, target_n: int = 150) -> None:
    """Create the solver's primal-only input from an identified N=100 solution."""
    o = loadmat(source_mat, struct_as_record=False, variable_names=["optimumOutput"])["optimumOutput"][0, 0]
    n = int(o.options[0, 0].N.item())
    if n != 100 or target_n < n:
        raise ValueError(f"Expected an N=100 source and an equal or finer target, got {n}, {target_n}")
    variables = o.optVars_nsc[0, 0]
    duration = float(variables.totalTime.item())
    if not np.isfinite(duration) or duration <= 0:
        raise ValueError("Invalid source step duration")
    origin = float(o.timeGrid[0, 0])
    state_phase = phase_nodes(n, STATE_NODES)
    control_phase = np.r_[0, phase_nodes(n, RADAU)]
    for time_vector, phase in ((o.timeGrid, state_phase), (o.timeNodes, control_phase)):
        np.testing.assert_allclose(time_vector.ravel(), origin + duration * phase, atol=1e-13, rtol=0)

    # Exercise the transfer against the actual source, including both copies
    # of a mesh boundary and every state/control channel, before refining it.
    same = transfer_fields(variables, n, n)
    for name, values in same.items():
        np.testing.assert_allclose(values, getattr(variables, name), atol=1e-10, rtol=1e-11)
    projected = transfer_fields(variables, n, target_n)
    scaling = o.scaling[0, 0]
    seed = {"optVars_nsc": projected,
            "scaling": {name: getattr(scaling, name) for name in scaling._fieldnames},
            "options": {"N": target_n, "weight_sweep_reference_mesh": n}}
    # The dimension-specific source multipliers and derived force/length
    # histories have no role in the initial guess on the new grid.
    with Path(output_mat).open("xb") as handle:
        savemat(handle, {"optimumOutput": seed})


def mesh_source(source: str) -> str:
    """Use N=100 bounds and normalizations in the isolated N=150 solver."""
    source = replace_once(source, "[Warm-start] primal+dual from N=%d base:",
                          "[Warm-start] transferred primal on N=%d mesh:")
    bounds = "[bounds_sc1,scaling1] = createScaledBounds(statesF1,nq,Options,d,NMuscle,jointi);"
    source = replace_once(source, bounds, r"""assert(Options.N == 150 && paretoStudy.active && strcmp(paretoStudy.athlete,'Nom'));
assert(prevSol.optimumOutput.options.N == Options.N);
assert(prevSol.optimumOutput.options.weight_sweep_reference_mesh == 100);
assert(~isfield(prevSol.optimumOutput,'lam_x_opt') && ~isfield(prevSol.optimumOutput,'lam_g_opt'));
referenceOptions = Options;
referenceOptions.N = 100;
[referenceStates,referenceTime,~,~,referenceNames] = processIKoutput(statesFname1,kinSF,referenceOptions,tau_root,d,nq,modelpath,osimModelName,[pathExpData 'IK_Splined\']);
assert(isequal(referenceNames,stateNames) && isequal(referenceStates.q_aux(1,:),statesF1.q_aux(1,:)));
[bounds_sc1,scaling1] = createScaledBounds(referenceStates,nq,referenceOptions,d,NMuscle,jointi);
% Only these three bounds are stored once per node in the nominal model.
% Copy the same N=100 columns to every N=150 state/collocation node.
for physicalField = {'q','qdot','uAcc'}
    name = physicalField{1};
    for side = {'lower','upper'}
        bound = bounds_sc1.(name).(side{1});
        assert(size(bound,2) == (d+1)*referenceOptions.N);
        assert(isequal(bound,repmat(bound(:,1),1,size(bound,2))));
        bounds_sc1.(name).(side{1}) = repmat(bound(:,1),1,(d+1)*Options.N);
        Options.weight_sweep_physical_bounds.(name).(side{1}) = bound(:,1).*scaling1.(name);
    end
end""")
    source = replace_once(source, "orig_totalTime = timeGrid1(end) - timeGrid1(1);",
                          "orig_totalTime = referenceTime(end) - referenceTime(1);")
    original = "obj_range1 = calcObjRange(nq,statesF1,percent_tol,scaling1,prevSol);"
    return replace_once(source, original, """obj_range1 = calcObjRange(nq,referenceStates,percent_tol,scaling1,prevSol);
assert(isequal(scaling1,prevSol.optimumOutput.scaling),'N=100 reference scaling differs from source solution');
Options.weight_sweep_reference_mesh = referenceOptions.N;
Options.weight_sweep_time_bounds_s = [totalTime_bounds_lb_nsc,totalTime_bounds_ub_nsc];
fprintf('[mesh] N=100 physical bounds, time range, initial pose and scaling verified for N=%d\\n', Options.N);""")
