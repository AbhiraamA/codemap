%% The recorder that runs inside your Elixir and Erlang programs.
%%
%% It uses the tracing that's built into the Erlang virtual machine: nothing in your code is touched, and the
%% machine tells one process of ours which functions are called. Only modules whose source is in your project are
%% followed. Functions that are too busy are only counted, and if we fall behind, tracing stops until we've caught
%% up, so messages to us can't fill the memory. If this process ever goes wrong, tracing ends and nothing else does.
-module(codemap_recorder).
-export([finish/1]).
-on_load(start_/0).                % loading this module is all it takes, so nothing else of Erlang's is woken up
%% Before version 27 only one process could trace at a time, so we'd break programs that do it themselves.
-if(?OTP_RELEASE < 27).
-error("Erlang 27 or newer is needed").
-endif.

%% Private names end in an underscore on purpose. Small maps are kept in the order in which their keys were first seen
%% by this machine, so if we used an ordinary name before your program does, its maps could come out in another order.

-define(BURST, 25).            % described calls per route, every tenth of a second
-define(BUSY, 1500).           % events from one function in a tenth of a second, before it's only counted
-define(BEHIND, 20000).        % messages waiting for us, before everything pauses
-define(LARGE, 3000).          % pieces in a value, before that function's values are no longer sent to us
-define(MEMORY, 48 * 1024 * 1024).   % words this process may use before the machine ends it
-define(BYTES, 400000000).     % and the most memory it may use with what's waiting for it, before everything pauses
-define(HELD, 200000).         % pieces in the events we hold back until we know who's behind them
-define(FLAGS, [call, return_to, arity, procs, send, monotonic_timestamp]).

-record(s, {session, dir, root, skip, out, buffer = [], size = 0, said = #{}, lang = unknown,
            mods = #{}, fns = #{}, count = 0, next = 0, window = 0, used = #{}, missed = #{}, events = #{},
            cold = #{}, pids = #{}, waiting = #{}, guard, offset, parents = #{}, ending = [], ahead = #{}, seen = #{}, deaf, script = false, told = #{}, gaps = false,
            held = #{}, weight = 0, turn = 0, asked = none, behind = #{}, sure = true, all_in = false, wanted = #{}, idle = 0}).
%% A process whose events wait for one of another process. See "who came first" below.
-record(held_, {key, from, turn, since, weight = 0, events = []}).
%% A process of yours. stack: [{Mfa, FnNumber, Call | null, Caller, has its own ending | tail, Message call | none}]
%% quiet: how many messages it sent outside your code, or muted_ if we've stopped listening to those. was: the last few
%% moments when it went into or out of a function, and where that left it: [{Time, {Call, FnNumber}}]
-record(p, {stack = [], by = none, group = none, open = none, quiet = 0, was = []}).

start_() ->
    case {os:getenv("CODEMAP_LIVE"), whereis(?MODULE)} of
        {false, _} -> ok;
        {Dir, undefined} ->
            Me = self(),
            %% It starts with room to spare (16 MB), so the machine's memory goes up and down less because of us.
            {Pid, Ref} = spawn_opt(fun() -> try begin_(Me, Dir) catch _:_ -> ok end end,
                [monitor, {priority, high}, {message_queue_data, off_heap}, {min_heap_size, 2000000}, {max_heap_size, #{size => ?MEMORY, kill => true, error_logger => false}}]),
            receive {Pid, ready_} -> ok; {'DOWN', Ref, _, _, _} -> ok after 5000 -> ok end,
            erlang:demonitor(Ref, [flush]),
            receive {Pid, ready_} -> ok after 0 -> ok end,
            ok;
        _ -> ok
    end.

begin_(Starter, Dir) ->
    register(?MODULE, self()),
    Session = erts_internal:trace_session_create(?MODULE, self(), []),
    Skip = comma_(os:getenv("CODEMAP_SKIP", ""), ""),
    Root = lists:reverse(slash_(lists:reverse(os:getenv("CODEMAP_ROOT", "")))),
    Guard = guard_(self(), Session),
    Deaf = spawn_opt(fun() -> stop_listening_(#s{session = Session}) end, [link, {priority, high}]),
    S = #s{session = Session, deaf = Deaf, dir = Dir, root = Root ++ "/", skip = ["deps", "_build" | Skip], guard = Guard,
           offset = erlang:time_offset(), window = erlang:monotonic_time(millisecond)},
    function_(S, on_load, first_look_()),
    counting_(S, on_load, true),
    S0 = read_script_(S),
    S1 = lists:foldl(fun({M, _}, A) -> case yours_(M, A) of false -> A; Rel -> counting_(A, {M, '_', '_'}, true), follow_(M, learn_(M, Rel, A)) end end, S0, code:all_loaded()),
    sends_(S1),
    processes_(S1, true),
    Starter ! {self(), ready_},
    self() ! {codemap_, exit_hook_, 0},
    loop_(S1).

%% Every module that's loaded is heard at first, so none of yours is missed. This turns off the ones that aren't yours,
%% in a process of its own because the machine takes its time over each.
stop_listening_(S) ->
    receive {not_yours_, M} ->
        catch erts_internal:trace_pattern(S#s.session, {M, '_', '_'}, false, [local, call_count]),     % both in one go
        stop_listening_(S) end.

%% ── the machine's tracing, in a session of our own: your program's own tracing goes on as if we weren't there ──
%% These are what the module `trace` calls. Your project can have a module with that name, and then loading Erlang's would
%% keep yours out. So we only use modules that every Erlang program has loaded before yours start.
function_(#s{session = T}, Mfa, Ms) -> erts_internal:trace_pattern(T, Mfa, Ms, [local]).
counting_(#s{session = T}, Mfa, On) -> erts_internal:trace_pattern(T, Mfa, On, [call_count]).
counted_(#s{session = T}, Mfa) -> case erts_internal:trace_info(T, Mfa, call_count) of {call_count, N} when is_integer(N) -> N; _ -> 0 end.
processes_(#s{session = T}, On) -> erts_internal:trace(T, processes, On, ?FLAGS).
listen_(#s{session = T}, Pid) -> catch erts_internal:trace(T, Pid, true, [send, monotonic_timestamp]).
mute_(#s{session = T}, Pid) -> catch erts_internal:trace(T, Pid, false, [send]).

%% Which messages between processes we want to hear about. Printing, loading code and answers aren't among them.
%% Of a question to a server only who asks it matters, so one that could be large isn't copied to us.
sends_(S) ->
    Skip = [{['_', '$1'], [{is_tuple, '$1'}, {'>', {tuple_size, '$1'}, 0}, {'=:=', {element, 1, '$1'}, Tag}], [{message, false}]}
            || Tag <- [io_request, io_reply, code_call, code_server, 'DOWN', 'EXIT', write, reply, ack]],
    Answer = {['_', '$1'], [{is_tuple, '$1'}, {'>', {tuple_size, '$1'}, 0},
              {'orelse', {is_reference, {element, 1, '$1'}}, {is_list, {element, 1, '$1'}}, {is_pid, {element, 1, '$1'}}}], [{message, false}]},
    Asked = [{['_', {'$gen_call', '_', '$1'}], [little_('$1')], []}, {['_', {'$gen_call', '_', '_'}], [], [{message, false}]}],
    Ms = Skip ++ Asked ++ [Answer, {'_', [], []}],
    erts_internal:trace_pattern(S#s.session, send, Ms, []).

%% ── what to ask for about each call ──
%% The arguments are copied to us, so big ones aren't asked for.
spec_(all, _) -> short_([{exception_trace}], [own_]);     % and say how it ends
spec_(no_ending_, _) -> short_([], []);
spec_(name, _) -> [{'_', [], [{message, {{{caller}, none}}}]}];
spec_(without_state_, 1) -> spec_(no_ending_, 1);
spec_(without_state_, A) -> [{vars_(A), [], [{message, {{{caller}, vars_(A - 1)}}}]}].

first_look_() -> small_() ++ spec_(name, 0).

%% Everything it's given, except long lists. Which are long is settled in forty steps, however long they are.
short_(First, Last) ->
    [{vars_(N), [{'=/=', beyond_(V, 40), []} || V <- Long],
      First ++ [{message, {list_to_tuple([{caller}, [case lists:member(V, Long) of true -> long_list_; _ -> V end || V <- vars_(N)] | Last])}}]}
     || N <- [1, 2, 3, 4], Long <- some_(vars_(N)), Long =/= []] ++
    [{'_', [], First ++ [{message, {list_to_tuple([{caller}, '$_' | Last])}}]}].
beyond_(V, 0) -> V;
beyond_(V, N) -> {tl, beyond_(V, N - 1)}.     % a list that's shorter than that makes the whole condition false
some_([]) -> [[]];
some_([V | Rest]) -> R = some_(Rest), [[V | X] || X <- R] ++ R.

vars_(N) -> [list_to_atom([$$ | integer_to_list(I)]) || I <- lists:seq(1, N)].
%% Never add a clause for functions without arguments here: with [] as its head, asking for '$_' reads memory that
%% isn't there and brings the whole machine down (seen in Erlang 28).
small_() ->
    [{vars_(N), [little_(V) || V <- vars_(N)], [{message, {{{caller}, '$_'}}}]} || N <- lists:seq(1, 6)].
little_(V) ->
    {'orelse', {is_atom, V}, {is_number, V}, {is_binary, V}, {is_pid, V}, {is_reference, V}, {is_function, V}, {'=:=', V, []},
     {'andalso', {is_tuple, V}, {'<', {tuple_size, V}, 7}}, {'andalso', {is_map, V}, {'<', {map_size, V}, 13}}}.

%% ── listening ──
loop_(S) ->
    receive M -> loop_(quietly_(M, S))
    after wait_(S) -> loop_(tick_(flush_(S)))
    end.

wait_(#s{size = 0, missed = M, cold = C, held = H}) when map_size(M) =:= 0, map_size(C) =:= 0, map_size(H) =:= 0 -> 1000;
wait_(#s{size = 0}) -> 100;
wait_(_) -> 0.

quietly_(M, S) ->
    try heard_(M, S) of
        S1 when S1#s.size > 60000 -> flush_(S1);
        S1 when map_size(S1#s.said) =/= map_size(S#s.said) -> flush_(S1);     % the program can stop at any moment
        S1 -> S1
    catch _:_ -> S
    end.

heard_({codemap_, Do, X}, S) -> asked_(Do, X, S);
heard_(M, S = #s{next = N}) when is_tuple(M), element(1, M) =:= trace_ts ->
    S1 = hear_(M, S#s{next = N + 1}),
    case N band 255 of
        0 ->
            S2 = tick_(S1),
            case process_info(self(), message_queue_len) of
                {_, L} when L > ?BEHIND -> pause_(S2);
                _ -> S2
            end;
        _ -> S1
    end;
heard_({trace_delivered, all, Ref}, S = #s{asked = {Ref, Turn}}) -> all_delivered_(Turn, S#s{asked = none});
heard_({trace_delivered, all, _}, S) ->
    S1 = flush_(write_("[\"bye\"]", report_(settle_(all_met_(let_go_(S#s{all_in = true})))))),
    [From ! Ref || {From, Ref} <- S1#s.ending],
    S1#s{ending = [], all_in = false};
heard_(_, S) -> S.

asked_(paused_, _, S) -> pause_(S);
asked_(finish, To, S) ->               % first wait for whatever the machine still has for us
    erlang:trace_delivered(all),
    S#s{ending = [To | S#s.ending]};
asked_(exit_hook_, N, S) ->            % Elixir runs these last of all when it's told to stop, and we'd miss the end otherwise
    case ets:whereis(elixir_config) of
        undefined when N < 2000 -> erlang:send_after(1, self(), {codemap_, exit_hook_, N + 1});
        undefined -> ok;
        _ -> try 'Elixir.System':at_exit(fun ?MODULE:finish/1) catch _:_ -> erlang:send_after(1, self(), {codemap_, exit_hook_, N + 1}) end
    end,
    S;
asked_(ahead_, {M, About}, S) ->
    S#s{ahead = (S#s.ahead)#{M => About}};
asked_(_, _, S) -> S.

finish(_) ->
    try
        Ref = make_ref(),
        whereis(?MODULE) ! {codemap_, finish, {self(), Ref}},
        receive Ref -> ok after 2000 -> ok end
    catch _:_ -> ok end.

%% ── keeping it all small ──
%% Another process keeps an eye on how far behind we are, as we can't while we're busy.
guard_(Us, Session) ->
    spawn_opt(fun() -> Ref = monitor(process, Us), watch_(Us, Session, Ref) end, [{priority, max}]).
watch_(Us, Session, Ref) ->
    receive {'DOWN', Ref, _, _, _} -> ok; {'EXIT', _, _} -> ok
    after 3 ->
        case process_info(Us, [message_queue_len, memory]) of
            [{_, L}, {_, B}] when L > 2 * ?BEHIND; B > ?BYTES ->
                catch processes_(#s{session = Session}, false),
                Us ! {codemap_, paused_, 0},
                receive carry_on_ -> ok; {'DOWN', Ref, _, _, _} -> ok after 10000 -> ok end,
                watch_(Us, Session, Ref);
            undefined -> ok;
            _ -> watch_(Us, Session, Ref)
        end
    end.

pause_(S0) ->                         % stop, throw away what's waiting, only count the busiest functions from now on
    S = let_go_(S0),
    processes_(S, false),
    Busy = drop_(#{}, erlang:trace_delivered(all)),
    S1 = lists:foldl(fun meet_/2, S#s{gaps = true}, lists:usort([M || {M, _, _} <- maps:keys(Busy)])),
    S2 = maps:fold(fun(Mfa, N, A) when N > 200 -> cool_(Mfa, A); (_, _, A) -> A end, S1, Busy),
    S3 = flush_(report_(settle_(S2))),
    S#s.guard ! carry_on_,
    processes_(S3, true),
    S3#s{pids = maps:map(fun(_, P) -> P#p{stack = [], by = none, open = none, quiet = 0, was = []} end, S3#s.pids), waiting = #{}, behind = #{}}.

meet_(M, S) when is_map_key(M, S#s.mods) -> S;
meet_(M, S) ->
    case yours_(M, S) of
        false -> S#s.deaf ! {not_yours_, M}, S#s{mods = (S#s.mods)#{M => false}};
        Rel -> follow_(M, learn_(M, Rel, S))
    end.

%% The machine itself counts every call of your functions, also while we're not listening. `told` is how many of them we've
%% passed on. So whatever went by unheard can be made up for, and a function that ran only then is known all the same.
all_met_(S = #s{gaps = false}) -> S;
all_met_(S) -> lists:foldl(fun({M, _}, A) -> meet_(M, A) end, S, code:all_loaded()).
settle_(S = #s{gaps = false}) -> S;
settle_(S) ->
    lists:foldl(fun(Mfa, A) -> case worth_it_(Mfa, A) of true -> element(2, make_up_(Mfa, A)); false -> A end end,
                S, [{M, F, A} || {M, Rel} <- maps:to_list(S#s.mods), Rel =/= false, {F, A} <- functions_(M)]).
make_up_(Mfa, S = #s{told = Told}) ->
    Old = maps:get(Mfa, Told, 0),
    case counted_(S, Mfa) of
        Old -> {same, S};
        N when N < Old -> {same, S#s{told = Told#{Mfa => N}}};     % its module was loaded again, so the machine began at 0
        N ->
            {Id, S1} = number_(Mfa, S#s{told = Told#{Mfa => N}}),
            {more, S1#s{missed = more_({maps:get(Mfa, S1#s.parents, -1), Id}, N - Old, S1#s.missed)}}
    end.
functions_(M) -> try erlang:get_module_info(M, functions) catch _:_ -> [] end.
worth_it_(Mfa = {M, F, _}, S) ->
    maps:get(M, S#s.mods, false) =/= false andalso not hidden_(F) andalso
        case S#s.fns of #{Mfa := {_, _, helper_}} -> false; _ -> true end.

drop_(Busy, Ref) ->                   % until the machine says that nothing is on its way any more
    receive
        {trace_ts, _, call, {M, F, A}, _, _} -> drop_(more_({M, F, A}, 1, Busy), Ref);
        M when is_tuple(M), element(1, M) =:= trace_ts -> drop_(Busy, Ref);
        {trace_delivered, all, Ref} -> Busy
    after 1000 -> Busy
    end.

more_(K, N, Map) -> Map#{K => maps:get(K, Map, 0) + N}.

cool_(Mfa, S = #s{cold = Cold}) when is_map_key(Mfa, Cold) -> S;
cool_(Mfa, S = #s{cold = Cold}) ->
    function_(S, Mfa, false),
    case worth_it_(Mfa, S) of
        true -> S#s{cold = Cold#{Mfa => 1}, gaps = true};
        false -> S
    end.

tick_(S = #s{window = W}) ->
    case erlang:monotonic_time(millisecond) of
        Now when Now - W >= 100 ->
            Hot = [Mfa || {Mfa, N} <- maps:to_list(S#s.events), N > ?BUSY],
            S1 = lists:foldl(fun cool_/2, report_(count_cold_(S)), Hot),
            S2 = case [1 || #held_{since = At} <- maps:values(S1#s.held), Now - At > 2000] of [] -> S1; _ -> let_go_(S1) end,
            (flush_(S2))#s{window = Now, used = #{}, events = #{}, idle = 0, waiting = fresh_(S2#s.waiting, Now),
                           behind = maps:filter(fun(_, {_, At}) -> Now - At < 5000 end, S2#s.behind)};
        _ -> S
    end.

fresh_(W, _) when map_size(W) =:= 0 -> W;
fresh_(W, Now) -> maps:filter(fun(_, [{_, _, At} | _]) -> Now - At < 5000; (_, []) -> false end, W).

report_(S = #s{missed = M}) when map_size(M) =:= 0 -> S;
report_(S) -> maps:fold(fun({A, B}, N, A1) -> write_(["[\"count\",", num_(A), $,, num_(B), $,, num_(N), "]"], A1) end, S#s{missed = #{}}, S#s.missed).

count_cold_(S = #s{cold = C}) when map_size(C) =:= 0 -> S;
count_cold_(S) ->
    maps:fold(fun(Mfa, _, A) ->
        case make_up_(Mfa, A) of
            {more, A1} -> A1;
            {same, A1} -> ask_(Mfa, A1), A1#s{cold = maps:remove(Mfa, A1#s.cold)}     % it has gone quiet: describe its calls again
        end
    end, S, S#s.cold).

comma_([$, | R], Word) -> [lists:reverse(Word) | comma_(R, "")];
comma_([C | R], Word) -> comma_(R, [C | Word]);
comma_([], Word) -> [lists:reverse(Word)].
slash_([$/ | R]) -> slash_(R);
slash_(L) -> L.

%% ── which modules are yours ──
yours_(M, S) ->
    case is_script_(M) of
        true when S#s.script =/= false -> S#s.script;
        true -> try relative_(filename:absname(code:which(M)), S) catch _:_ -> false end;
        false -> compiled_here_(M, S)
    end.
is_script_(M) -> binary:match(atom_to_binary(M), <<"__escript__">>) =/= nomatch.     % the made-up name of an escript's module
compiled_here_(M, S) ->
    try erlang:get_module_info(M, compile) of
        Info -> case proplists:get_value(source, Info) of undefined -> false; Path -> relative_(unicode:characters_to_list(Path), S) end
    catch _:_ -> false end.

relative_(Path, S = #s{root = Root}) ->
    case strip_(Root, Path) of
        false -> inside_(strip_(Root, real_(Path, Root)), S);
        Rel -> case inside_(Rel, S) of false -> inside_(strip_(Root, real_(Path, Root)), S); Ok -> Ok end
    end.
inside_(false, _) -> false;
inside_(Rel, #s{skip = Skip}) ->
    case [D || D <- lists:droplast(filename:split(Rel)), lists:member(D, Skip)] of [] -> Rel; _ -> false end.
strip_(Pre, Path) -> case lists:prefix(Pre, Path) of true -> lists:nthtail(length(Pre), Path); false -> false end.

%% rebar3 builds through links that lead back to your files. A library can say that it was made in a folder like
%% /home/runner, and only looking there can take a Mac a quarter of a second, so that's left alone.
real_(Path, Root) ->
    case {filename:split(Path), filename:split(Root)} of
        {["/", Same | _] = P, ["/", Same | _]} -> in_folder_(P);
        {["/", Top | _] = P, ["/", Ours | _]} ->                     % /var is really /private/var there
            case prim_file:read_link("/" ++ Top) of
                {ok, To} -> case filename:split(filename:join("/", To)) of ["/", Ours | _] -> in_folder_(P); _ -> Path end;
                _ -> Path
            end;
        {P, _} -> in_folder_(P)
    end.
in_folder_(P) ->
    Dir = lists:droplast(P),
    There = case get({folder_, Dir}) of undefined -> X = real_(Dir, "", 0), put({folder_, Dir}, X), X; Y -> Y end,
    filename:join(There, lists:last(P)).
real_([], Done, _) -> Done;
real_(Rest, Done, N) when N > 40 -> filename:join([Done | Rest]);
real_([".." | Rest], Done, N) -> real_(Rest, filename:dirname(Done), N);
real_([D | Rest], Done, N) ->
    Here = filename:join(Done, D),
    case prim_file:read_link(Here) of
        {ok, To} -> real_(filename:split(filename:join(Done, To)) ++ Rest, "", N + 1);
        _ -> real_(Rest, Here, N)
    end.

%% Learn what a module of yours contains. follow() then asks for its calls in more detail.
learn_(M, Rel, S0) ->
    Key = case is_script_(M) of true -> script; false -> atom_to_binary(M) end,
    {About, S} = case S0#s.ahead of
        #{Key := Known} -> {Known, S0#s{ahead = maps:remove(Key, S0#s.ahead)}};
        _ -> {about_(M, Key, Rel, S0), neighbours_(M, S0)}
    end,
    S#s{mods = (S#s.mods)#{M => Rel},
        fns = maps:fold(fun({F, A}, V, Fns) ->
            try Fns#{{M, binary_to_existing_atom(F), A} => V} catch _:_ -> Fns end
        end, S#s.fns, About)}.

%% Every change takes the machine a quarter of a millisecond, so there's one for the module and one for each exception.
follow_(M, S) ->
    Usual = case [1 || {{X, _, _}, {_, _, all}} <- maps:to_list(S#s.fns), X =:= M] of [] -> no_ending_; _ -> all end,
    function_(S, {M, '_', '_'}, spec_(Usual, 0)),
    [function_(S, Mfa, spec_(How, A)) || {Mfa = {X, _, A}, {_, _, How}} <- maps:to_list(S#s.fns), X =:= M, How =/= Usual, How =/= helper_],
    S.

%% Reading a module takes some milliseconds, so read the others next to it before they're used.
neighbours_(M, S = #s{seen = Seen}) ->
    case catch code:which(M) of
        Path when is_list(Path), Path =/= [] ->
            Dir = filename:dirname(Path),
            case Seen of
                #{Dir := _} -> S;
                _ ->
                    Us = self(),
                    spawn_opt(fun() -> {ok, All} = prim_file:list_dir(Dir), read_all_([filename:join(Dir, F) || F <- lists:sort(All), lists:suffix(".beam", F)], Us) end,
                              [{priority, low}, {max_heap_size, #{size => ?MEMORY, kill => true, error_logger => false}}]),
                    S#s{seen = Seen#{Dir => 1}}
            end;
        _ -> S
    end.
read_all_([], _) -> ok;
read_all_([File | Rest], Us) ->
    try in_beam_(File) of {_, _} = X -> Us ! {codemap_, ahead_, X}; _ -> ok catch _:_ -> ok end,
    case is_process_alive(Us) of true -> read_all_(Rest, Us); false -> ok end.

ask_(Mfa = {_, _, A}, S) ->
    case S#s.fns of
        #{Mfa := {_, _, How}} -> function_(S, Mfa, spec_(How, A));
        _ -> function_(S, Mfa, spec_(no_ending_, A))
    end.

hidden_(F) ->                         % made by the compiler, not written by you
    case atom_to_list(F) of
        "-" ++ _ -> true; "__" ++ _ -> true; "MACRO-" ++ _ -> true;
        "module_info" -> true; "behaviour_info" -> true; "child_spec" -> true; _ -> false
    end.

%% ── reading a module: lines, the names of arguments, and which functions go round in circles ──
%% #{{Name, Arity} => {Line, [ArgumentName], How}}
%% Small maps are kept in the order their keys were first used in this machine. So that yours stay in the order they'd
%% be in without us, nothing here may make an atom: every name stays text.
about_(M, Key, Rel, S) ->
    try in_beam_(code:which(M)) of
        {_, About} -> About;
        none -> from_source_(Key, filename:join(S#s.root, Rel))
    catch _:_ -> try from_source_(Key, filename:join(S#s.root, Rel)) catch _:_ -> #{} end
    end.

in_beam_(File) ->
    {ok, <<"FOR1", _:32, "BEAM", Chunks/binary>>} = prim_file:read_file(File),
    case term_(chunk_(Chunks)) of
        {<<"debug_info_v1">>, _, {<<"elixir_v1">>, #{<<"module">> := M, <<"definitions">> := Defs}, _}} -> {M, elixir_forms_(M, Defs)};
        {<<"debug_info_v1">>, _, {Forms, _}} when is_list(Forms) ->
            [M | _] = [X || {<<"attribute">>, _, <<"module">>, X} <- Forms],
            {M, erlang_forms_(M, Forms)};
        _ -> none
    end.
chunk_(<<"Dbgi", N:32, Data:N/binary, _/binary>>) -> Data;
chunk_(<<_:32, N:32, Rest/binary>>) -> Skip = (N + 3) band bnot 3, <<_:Skip/binary, More/binary>> = Rest, chunk_(More).

%% Like binary_to_term, with atoms as text and text as {text, ...}.
term_(<<131, 80, _:32, Z/binary>>) -> element(1, t_(zlib:uncompress(Z)));
term_(<<131, B/binary>>) -> element(1, t_(B)).
t_(<<119, N, A:N/binary, R/binary>>) -> {A, R};
t_(<<118, N:16, A:N/binary, R/binary>>) -> {A, R};
t_(<<115, N, A:N/binary, R/binary>>) -> {A, R};
t_(<<100, N:16, A:N/binary, R/binary>>) -> {A, R};
t_(<<97, I, R/binary>>) -> {I, R};
t_(<<98, I:32/signed, R/binary>>) -> {I, R};
t_(<<104, N, R/binary>>) -> many_(N, R, []);
t_(<<105, N:32, R/binary>>) -> many_(N, R, []);
t_(<<106, R/binary>>) -> {[], R};
t_(<<107, N:16, L:N/binary, R/binary>>) -> {binary_to_list(L), R};
t_(<<108, N:32, R/binary>>) -> {T, R1} = many_(N, R, []), {End, R2} = t_(R1), {tuple_to_list(T) ++ case is_list(End) of true -> End; _ -> [] end, R2};
t_(<<109, N:32, B:N/binary, R/binary>>) -> {{text, B}, R};
t_(<<77, N:32, _, _:N/binary, R/binary>>) -> {bits, R};
t_(<<70, F:64/float, R/binary>>) -> {F, R};
t_(<<110, N, _, _:N/binary, R/binary>>) -> {0, R};
t_(<<111, N:32, _, _:N/binary, R/binary>>) -> {0, R};
t_(<<113, R/binary>>) -> {_, R1} = many_(3, R, []), {function, R1};
t_(<<112, N:32, R/binary>>) -> Skip = N - 4, <<_:Skip/binary, R1/binary>> = R, {function, R1};
t_(<<116, N:32, R/binary>>) -> pairs_(N, R, #{}).
many_(0, R, Acc) -> {list_to_tuple(lists:reverse(Acc)), R};
many_(N, R, Acc) -> {X, R1} = t_(R), many_(N - 1, R1, [X | Acc]).
pairs_(0, R, Acc) -> {Acc, R};
pairs_(N, R, Acc) -> {K, R1} = t_(R), {V, R2} = t_(R1), pairs_(N - 1, R2, Acc#{K => V}).

%% Found: [{{Name, Arity}, Line, [ArgumentName], [what it ends by calling]}]
sorted_out_(Found) ->
    Ends = maps:from_list([{K, E} || {K, _, _, E} <- Found]),
    Lines = lists:foldl(fun({{F, A}, L, _, _}, D) -> maps:update_with({F, L}, fun(B) -> max(A, B) end, A, D) end, #{}, Found),
    maps:from_list([{K, {L, N, case Lines of
        #{{F, L} := More} when More > A -> helper_;     % add/1, that Elixir made for add(item, qty \\ 1)
        _ -> how_(K, Ends) end}} || {K = {F, A}, L, N, _} <- Found]).

%% The machine can't forget a function that has to say how it ended. One that ends by calling itself, as the loop of a
%% server does, would use up more and more memory, so those aren't asked.
how_({F, A}, _) when F =:= <<"handle_call">>, A =:= 3; F =:= <<"handle_cast">>, A =:= 2; F =:= <<"handle_info">>, A =:= 2;
                    F =:= <<"handle_continue">>, A =:= 2; F =:= <<"terminate">>, A =:= 2; F =:= <<"handle_event">>, A > 2;
                    F =:= <<"code_change">>, A =:= 3; F =:= <<"handle_in">>, A =:= 3 -> without_state_;
how_({<<"child_spec">>, _}, _) -> helper_;
how_(K = {F, _}, Ends) ->
    case binary:match(F, <<" (overridable">>) of
        nomatch -> case reach_(maps:get(K, Ends, []), Ends, K, #{}) of true -> no_ending_; false -> all end;
        _ -> helper_
    end.
reach_([], _, _, _) -> false;
reach_([K | _], _, K, _) -> true;
reach_([X | Rest], G, K, Seen) when is_map_key(X, Seen) -> reach_(Rest, G, K, Seen);
reach_([X | Rest], G, K, Seen) -> reach_(maps:get(X, G, []) ++ Rest, G, K, Seen#{X => 1}).

erlang_forms_(M, Forms) ->
    sorted_out_([{{F, A}, line_(L), names_(A, [P || {_, _, P, _, _} <- C]), lists:usort([T || {_, _, _, _, B} <- C, T <- tail_(B, M)])}
                || {<<"function">>, L, F, A, C} <- Forms]).
line_(L) when is_integer(L) -> L;
line_({L, _}) when is_integer(L) -> L;
line_(L) when is_list(L) -> case [X || {K, X} <- L, K =:= <<"location">> orelse K =:= <<"line">>] of [X | _] -> line_(X); [] -> 1 end;
line_(_) -> 1.

tail_([], _) -> [];
tail_(Body, M) when is_list(Body) -> tail_(lists:last(Body), M);
tail_({<<"call">>, _, {<<"atom">>, _, F}, A}, _) -> [{F, length(A)}];
tail_({<<"call">>, _, {<<"remote">>, _, {<<"atom">>, _, M}, {<<"atom">>, _, F}}, A}, M) -> [{F, length(A)}];
tail_({<<"case">>, _, _, C}, M) -> tails_(C, M);
tail_({<<"if">>, _, C}, M) -> tails_(C, M);
tail_({<<"receive">>, _, C}, M) -> tails_(C, M);
tail_({<<"receive">>, _, C, _, After}, M) -> tails_(C, M) ++ tail_(After, M);
tail_({<<"block">>, _, B}, M) -> tail_(B, M);
tail_({<<"try">>, _, _, Of, Catch, []}, M) -> tails_(Of, M) ++ tails_(Catch, M);
tail_({<<"maybe">>, _, B}, M) -> tail_(B, M);
tail_(_, _) -> [].
tails_(Clauses, M) -> [T || {<<"clause">>, _, _, _, B} <- Clauses, T <- tail_(B, M)].

names_(A, Heads) -> [name_([lists:nth(I, P) || P <- Heads]) || I <- lists:seq(1, A)].
name_([]) -> "";
name_([{<<"var">>, _, V} | Rest]) when is_binary(V) -> or_next_(tidy_(V), Rest);
name_([{<<"match">>, _, A, B} | Rest]) -> name_([A, B | Rest]);
name_([{'=', _, [A, B]} | Rest]) -> name_([A, B | Rest]);
name_([{<<"=">>, _, [A, B]} | Rest]) -> name_([A, B | Rest]);
name_([{'\\\\', _, [A, _]} | Rest]) -> name_([A | Rest]);
name_([{V, _, C} | Rest]) when is_binary(V), C =:= nil orelse C =:= <<"nil">> orelse is_binary(C) andalso byte_size(C) > 6 andalso binary_part(C, 0, 7) =:= <<"Elixir.">> -> or_next_(tidy_(V), Rest);
name_([_ | Rest]) -> name_(Rest).
or_next_("", Rest) -> name_(Rest);
or_next_(N, _) -> N.
tidy_(<<$_, R/binary>>) -> tidy_(R);
tidy_(V) -> unicode:characters_to_list(V).

%% Elixir keeps its own form: {Name, Meta, Arguments}
elixir_forms_(M, Defs) ->
    sorted_out_([{{F, A}, line_(Meta), names_(A, [P || {_, P, _, _} <- C]), lists:usort([T || {_, _, _, B} <- C, T <- last_step_(B, M)])}
                || {{F, A}, Kind, Meta, C} <- Defs, Kind =:= <<"def">> orelse Kind =:= <<"defp">>]).

last_step_({<<"__block__">>, _, B = [_ | _]}, M) -> last_step_(lists:last(B), M);
last_step_({<<"case">>, _, [_, Do]}, M) -> branches_(Do, M);
last_step_({X, _, [Do]}, M) when X =:= <<"cond">>; X =:= <<"receive">> -> branches_(Do, M);
last_step_({<<"with">>, _, L = [_ | _]}, M) -> branches_(lists:last(L), M);
last_step_({<<"try">>, _, _}, _) -> [];
last_step_({{<<".">>, _, [M, F]}, _, A}, M) when is_binary(F), is_list(A) -> [{F, length(A)}];
last_step_({F, _, A}, _) when is_binary(F), is_list(A) -> [{F, length(A)}];
last_step_(_, _) -> [].
branches_(Do, M) when is_list(Do) ->
    lists:append([case X of
        {_, Clauses} when is_list(Clauses) -> [T || {<<"->">>, _, [_, B]} <- Clauses, T <- last_step_(B, M)];
        {_, Body} -> last_step_(Body, M);
        _ -> [] end || X <- Do]);
branches_(_, _) -> [].

%% Modules made while running (tests, scripts) leave nothing to read them from, so look in the source.
from_source_(Key, Path) -> proplists:get_value(Key, in_source_(Path), #{}).

in_source_(Path) ->
    {ok, Text} = prim_file:read_file(Path),
    case filename:extension(Path) of
        Ext when Ext =:= ".ex"; Ext =:= ".exs" ->
            {ok, Ast} = 'Elixir.Code':string_to_quoted(Text, [{emit_warnings, false}, {static_atoms_encoder, fun(N, _) -> {ok, N} end}]),
            [{M, in_module_(definitions_(Ast, <<"Elixir">>, M, []))} || M <- lists:usort(modules_(Ast, <<"Elixir">>))];
        _ ->                         % an escript: its first line isn't Erlang
            {ok, Tokens, _} = erl_scan:string("%" ++ unicode:characters_to_list(Text)),
            {_, Forms} = lists:foldl(fun(T = {dot, _}, {Form, Done}) -> {[], [lists:reverse([T | Form]) | Done]}; (T, {Form, Done}) -> {[T | Form], Done} end, {[], []}, Tokens),
            Read = [term_(term_to_binary(X)) || F <- lists:reverse(Forms), {ok, X} <- [catch erl_parse:parse_form(F)]],
            [{script, erlang_forms_(script, Read)}]
    end.

%% What macros in the source turn into isn't known here, so any function that might call itself counts as a loop.
in_module_(Found) ->
    Whole = lists:foldl(fun({K, L, N, B}, D) ->     % every clause of a function together. The last one comes first
        case D of
            #{K := {_, N0, B0}} -> D#{K := {L, [case X of "" -> Y; _ -> X end || {X, Y} <- lists:zip(N, N0)], [B | B0]}};
            _ -> D#{K => {L, N, [B]}}
        end end, #{}, Found),
    Names = maps:map(fun(_, {_, _, B}) -> called_(B, []) end, Whole),
    Ends = maps:map(fun(_, Called) -> [K || K = {F, _} <- maps:keys(Whole), lists:member(F, Called)] end, Names),
    maps:map(fun(K, {L, N, _}) -> {L, N, how_(K, Ends)} end, Whole).
called_({F, _, A}, Acc) when is_binary(F) -> called_(A, [F | Acc]);
called_({A, B}, Acc) -> called_(B, called_(A, Acc));
called_({F, _, A}, Acc) -> called_(A, called_(F, Acc));
called_([H | T], Acc) -> called_(T, called_(H, Acc));
called_(_, Acc) -> Acc.

within_(In, Parts) -> iolist_to_binary([In, [[$., P] || P <- Parts, is_binary(P)]]).
modules_({<<"defmodule">>, _, [{'__aliases__', _, Parts} | Rest]}, In) -> M = within_(In, Parts), [M | modules_(Rest, M)];
modules_(T, In) when is_tuple(T) -> modules_(tuple_to_list(T), In);
modules_([H | T], In) -> modules_(H, In) ++ modules_(T, In);
modules_(_, _) -> [].

%% A script can be over in a moment, so what it contains is worth knowing before it starts.
read_script_(S) ->
    Us = self(),
    case [A || A <- lists:sublist(init:get_plain_arguments(), 6), lists:member(filename:extension(A), [".exs", ".ex", ".escript"])] of
        [Path | _] ->
            spawn(fun() -> try [Us ! {codemap_, ahead_, X} || X <- in_source_(Path)] catch _:_ -> ok end end),
            try relative_(filename:absname(Path), S) of
                false -> S;
                Rel -> flush_(start_log_(S#s{script = Rel}))
            catch _:_ -> S end;
        [] -> S
    end.

definitions_({<<"defmodule">>, _, [{'__aliases__', _, Parts} | Rest]}, In, M, Acc) -> definitions_(Rest, within_(In, Parts), M, Acc);
definitions_({D, Meta, [Head | Rest]}, M, M, Acc) when D =:= <<"def">>; D =:= <<"defp">> ->
    case plain_head_(Head) of
        {F, Args} when is_binary(F) ->
            Least = length([1 || A <- Args, not has_default_(A)]),
            [{{F, N}, proplists:get_value(line, Meta, 1), names_(N, [Args]), Rest} || N <- lists:seq(Least, length(Args))] ++ Acc;
        _ -> Acc
    end;
definitions_({<<"test">>, Meta, [Name | Rest]}, M, M, Acc) when is_binary(Name) ->
    [{{<<"test ", Name/binary>>, 1}, proplists:get_value(line, Meta, 1), ["context"], Rest} | Acc];
definitions_({<<"describe">>, _, [Name | Rest]}, M, M, Acc) when is_binary(Name) ->
    [{{case F of <<"test ", T/binary>> -> <<"test ", Name/binary, " ", T/binary>>; _ -> F end, A}, L, N, B} || {{F, A}, L, N, B} <- definitions_(Rest, M, M, [])] ++ Acc;
definitions_(T, In, M, Acc) when is_tuple(T) -> definitions_(tuple_to_list(T), In, M, Acc);
definitions_([H | T], In, M, Acc) -> definitions_(T, In, M, definitions_(H, In, M, Acc));
definitions_(_, _, _, Acc) -> Acc.

plain_head_({'when', _, [H | _]}) -> plain_head_(H);
plain_head_({F, _, Args}) when is_list(Args) -> {F, Args};
plain_head_({F, _, _}) -> {F, []};
plain_head_(_) -> none.
has_default_({'\\\\', _, _}) -> true;
has_default_(_) -> false.

%% ── who came first ──
%% The machine hands us what one process did in the right order, but what two processes did can come in any order: a new
%% process may be heard, and be over, before the function that started it. So whoever starts a process, asks a server
%% something or tells it something is looked up when *that* process says so, in between its own calls. Until then,
%% what we hear of the other one is held back. If it never comes (we only listen to some messages), the machine tells us
%% when all that had happened by now has reached us, and then we go on without it. So nothing waits for long. Whoever
%% we can't be sure of is left out: a map with a link missing is better than one with a wrong link.
hear_(E, S = #s{held = Held, wanted = Wanted}) ->
    Pid = element(2, E),
    case Held of
        #{Pid := H} -> hold_(Pid, H, E, S);
        _ when is_map_key(Pid, Wanted) ->     % so until now they were where they asked it
            #{Pid := {Server, Key, T}} = Wanted,
            case element(tuple_size(E), E) > T of
                true -> hear_now_(E, Pid, known_(Key, Server, top_(process_(Pid, S)), S#s{wanted = maps:remove(Pid, Wanted)}));
                false -> hear_now_(E, Pid, S)
            end;
        _ -> hear_now_(E, Pid, S)
    end.
hear_now_(E, Pid, S = #s{held = Held}) ->
    case Held of
        #{Pid := H} -> hold_(Pid, H, E, S);
        _ ->
            case S#s.sure andalso unknown_(E, S) of
                false -> event_(E, S);
                {Key, From} ->
                    S0 = case Key of {asked_, _} -> S#s{wanted = (S#s.wanted)#{From => {Pid, Key, element(tuple_size(E), E)}}}; _ -> S end,
                    S1 = #s{turn = Turn} = ask_when_(S0),
                    hold_(Pid, #held_{key = Key, from = From, turn = Turn, since = erlang:monotonic_time(millisecond)}, E, S1)
            end
    end.

hold_(Pid, H, E, S) ->
    W = case pieces_(E, ?LARGE) of 0 -> 10 * ?LARGE; Left -> ?LARGE - Left end,
    S1 = S#s{weight = S#s.weight + W, held = (S#s.held)#{Pid => H#held_{weight = H#held_.weight + W, events = [E | H#held_.events]}}},
    case S1#s.weight > ?HELD of true -> let_go_(S1); false -> S1 end.

%% One question to the machine at a time. What's held from now on needs an answer to a question that's still to be asked.
ask_when_(S = #s{asked = none, turn = N}) -> S#s{asked = {erlang:trace_delivered(all), N + 1}, turn = N + 1};
ask_when_(S = #s{asked = {_, N}}) -> S#s{turn = N + 1}.

%% What we'd have to hear first: {what, the process it should come from}
unknown_({trace_ts, Pid, spawned, By, _, _}, #s{behind = B}) ->
    By =/= self() andalso node(By) =:= node() andalso not is_map_key({born_, Pid}, B) andalso {{born_, Pid}, By};
unknown_({trace_ts, Pid, call, Mfa = {M, F, _}, Extra, T}, S) when F =:= handle_call; F =:= handle_cast; F =:= handle_info ->
    P = process_(Pid, S),
    Caller = case is_tuple(Extra) andalso element(1, Extra) of false -> undefined; C -> C end,
    case message_(P, Caller, Mfa) andalso element(2, Extra) of
        [_, {From, _} = Tag | _] when F =:= handle_call, is_pid(From) ->
            node(From) =:= node() andalso not is_map_key({asked_, Tag}, S#s.behind) andalso was_in_(From, T, S) =:= unsure_ andalso is_yours_(M, S) andalso {{asked_, Tag}, From};
        [Msg | _] when F =/= handle_call ->
            not is_map_key({full_, Pid}, S#s.behind) andalso not lists:keymember(Msg, 1, maps:get(Pid, S#s.waiting, []))
                andalso is_yours_(M, S) andalso {{told_, Msg}, none};
        _ -> false
    end;
unknown_(_, _) -> false.
is_yours_(M, S) -> case S#s.mods of #{M := Rel} -> Rel =/= false; _ -> yours_(M, S) =/= false end.

%% Now it's known. Whoever waited for it goes on from there.
known_(Key, Pid, By, S = #s{behind = B}) ->
    came_(Pid, Key, S#s{behind = (case map_size(B) < 20000 of true -> B; false -> #{} end)#{Key => {By, erlang:monotonic_time(millisecond)}}}).
came_(Pid, Key, S) ->
    case S#s.held of
        #{Pid := H = #held_{key = Key}} -> again_from_(lists:reverse(H#held_.events), forget_(Pid, H, S));
        _ -> S
    end.
forget_(Pid, H, S) -> S#s{held = maps:remove(Pid, S#s.held), weight = S#s.weight - H#held_.weight, wanted = maps:remove(H#held_.from, S#s.wanted)}.
again_from_(Events, S) -> lists:foldl(fun(E, A) -> try hear_(E, A) catch _:_ -> A end end, S, Events).

%% It isn't coming. Those who wait for someone who is held back too go after them.
all_delivered_(Turn, S) ->
    S1 = (give_up_(fun(#held_{turn = N, from = From}, A) -> N =< Turn andalso not is_map_key(From, A#s.held) end, S#s{all_in = true}))#s{all_in = false},
    case map_size(S1#s.held) of
        0 -> S1;
        _ when S1#s.asked =:= none -> S1#s{asked = {erlang:trace_delivered(all), S1#s.turn}};
        _ -> S1
    end.
let_go_(S = #s{held = H}) when map_size(H) =:= 0 -> S;
let_go_(S) ->
    S1 = give_up_(fun(#held_{from = From}, A) -> not is_map_key(From, A#s.held) end, S),
    S2 = give_up_(fun(_, _) -> true end, S1#s{sure = false}),
    S2#s{sure = S#s.sure}.
give_up_(Which, S) ->
    Order = lists:sort([{H#held_.from =:= none, H#held_.turn, Pid} || {Pid, H} <- maps:to_list(S#s.held)]),
    lists:foldl(fun({_, Turn, Pid}, A) ->
        case A#s.held of
            #{Pid := H = #held_{turn = Turn}} ->
                case Which(H, A) of
                    true ->
                        [First | Rest] = lists:reverse(H#held_.events),
                        A1 = forget_(Pid, H, A),
                        again_from_(Rest, try event_(First, A1) catch _:_ -> A1 end);
                    false -> A
                end;
            _ -> A
        end end, S, Order).

%% ── events ──
event_({trace_ts, Pid, call, Mfa = {M, _, _}, Extra, T}, S) ->
    case S#s.mods of
        #{M := false} -> S;
        #{M := _} -> moved_(Pid, T, called_now_(Pid, Mfa, Extra, T, S));
        _ ->
            case yours_(M, S) of
                false -> meet_(M, S);
                Rel -> follow_(M, flush_(moved_(Pid, T, called_now_(Pid, Mfa, Extra, T, learn_(M, Rel, S)))))
            end
    end;
event_({trace_ts, Pid, return_from, Mfa, V, T}, S) -> moved_(Pid, T, ended_(Pid, Mfa, <<"gives back">>, V, T, S));
event_({trace_ts, Pid, exception_from, Mfa, {_, V}, T}, S) -> moved_(Pid, T, ended_(Pid, Mfa, <<"fails">>, V, T, S));
event_({trace_ts, Pid, return_to, Mfa, T}, S) -> moved_(Pid, T, back_in_(Pid, Mfa, T, S));
event_({trace_ts, Pid, spawn, New, _, _}, S) -> known_({born_, New}, New, top_(process_(Pid, S)), S);
event_({trace_ts, Pid, spawned, _, Mfa, T}, S) -> born_(Pid, Mfa, T, S);
event_({trace_ts, Pid, exit, Why, T}, S) -> died_(Pid, Why, T, S);
event_({trace_ts, Pid, send, Msg, To, T}, S) -> sent_(Pid, Msg, To, T, S);
event_(_, S) -> S.

moved_(Pid, T, S = #s{pids = Pids}) ->
    case Pids of #{Pid := P} -> S#s{pids = Pids#{Pid := P#p{was = [{T, top_(P)} | lists:sublist(P#p.was, 15)]}}}; _ -> S end.
process_(Pid, #s{pids = P}) -> maps:get(Pid, P, #p{}).
keep_(Pid, P, S) -> S#s{pids = (S#s.pids)#{Pid => P}}.

plain_({M, F, A}) ->                  % '-create/2-fun-0-' is a piece of create/2
    case atom_to_list(F) of
        "-" ++ Rest ->
            try {Name, [$/ | More]} = split_at_(Rest, $/), N = list_to_integer(lists:takewhile(fun(C) -> C >= $0 andalso C =< $9 end, More)), {M, list_to_existing_atom(Name), N}
            catch _:_ -> {M, F, A} end;
        _ -> {M, F, A}
    end;
plain_(X) -> X.
split_at_(L, C) -> lists:splitwith(fun(X) -> X =/= C end, L).

called_now_(Pid, Mfa = {_, F, _}, Extra, T, S0) ->
    case hidden_(F) orelse is_map_key(Mfa, S0#s.fns) andalso element(3, map_get(Mfa, S0#s.fns)) =:= helper_ of true -> S0#s{events = more_(Mfa, 1, S0#s.events)}; false ->
    {From, Args, Ending} = case Extra of {X, Y} -> {X, Y, tail}; {X, Y, own_} -> {X, Y, own_}; _ -> {undefined, none, tail} end,
    Caller = plain_(From),
    S1 = S0#s{events = more_(Mfa, 1, S0#s.events)},
    P0 = case process_(Pid, S1) of
        P9 = #p{quiet = muted_} -> listen_(S1, Pid), P9#p{quiet = 0};      % so it does run your code after all
        P9 -> P9
    end,
    {P1, S2} = settle_stack_(P0, Caller, Mfa, T, S1),
    {P2, Parent, Message, S3} = who_(Pid, P1, Caller, Mfa, Args, T, S2),
    {Id, S4} = number_(Mfa, S3),
    {_, Up} = Parent,
    S5 = S4#s{parents = (S4#s.parents)#{Mfa => Up}},
    {Call, S6} = case S5#s.cold of
        #{Mfa := _} -> {null, S5};    % the machine's own count has this one already
        _ -> begin_call_(Parent, Id, fun() -> given_(Mfa, Args, S5) end, T, S5#s{told = more_(Mfa, 1, S5#s.told)})
    end,
    P3 = P2#p{stack = [{Mfa, Id, Call, From, Ending, Message} | P2#p.stack]},
    S7 = too_deep_(Mfa, P3#p.stack, S6),
    keep_(Pid, P3, too_large_(Mfa, Args, S7))
    end.

%% Functions that don't report their own ending may still be on the stack. We always hear when control goes back to a
%% caller, so if one is still there and *its* caller seems to be calling now, it ended by calling this: f() -> g().
%% When that goes round in circles, as in a server's loop, the round before it is over.
settle_stack_(P = #p{stack = [{Top, _, _, From, tail, _} | Rest]}, Caller, Mfa, T, S) when Top =/= Caller ->
    case plain_(From) =:= Caller of
        true -> case circle_(P#p.stack, Caller, Mfa) of true -> again_(P, Mfa, T, S); false -> {P, S} end;
        false ->
            case lists:keymember(Caller, 1, Rest) of
                true -> {P1, S1} = close_(P, T, S), settle_stack_(P1, Caller, Mfa, T, S1);
                false -> {P, S}
            end
    end;
settle_stack_(P, _, _, _, S) -> {P, S}.
circle_([{Mfa, _, _, _, tail, _} | _], _, Mfa) -> true;
circle_([{_, _, _, From, tail, _} | R], Caller, Mfa) -> plain_(From) =:= Caller andalso circle_(R, Caller, Mfa);
circle_(_, _, _) -> false.
again_(P = #p{stack = [{Top, _, _, _, _, _} | _]}, Mfa, T, S) ->
    {P1, S1} = close_(P, T, S),
    case Top of Mfa -> {P1, S1}; _ -> again_(P1, Mfa, T, S1) end.

%% Who made this call: {{Call | null, FnNumber}, ...}
who_(Pid, P, Caller, Mfa, Args, T, S) ->
    case message_(P, Caller, Mfa) of
        true -> arrived_(Pid, P, Mfa, Args, T, S);
        false ->
            Parent = case P#p.stack of
                [{_, Id, Call, _, _, _} | _] -> {Call, Id};
                [] -> case S#s.fns of
                    #{Caller := _} when P#p.open =:= none -> {null, element(1, number_(Caller, S))};
                    _ -> case P#p.open of none -> P#p.by; O -> O end
                end
            end,
            {P, case Parent of none -> {null, -1}; _ -> Parent end, none, S}
    end.

%% Is it a server process that hands a message over to your code?
message_(#p{stack = [_ | _]}, _, _) -> false;
message_(_, {G, _, _}, {_, F, A}) ->
    lists:member(G, [gen_server, gen_statem, gen_event]) andalso
    lists:member({F, A}, [{init, 1}, {handle_call, 3}, {handle_cast, 2}, {handle_info, 2}, {handle_continue, 2}, {handle_event, 2}, {handle_event, 4}, {terminate, 2}]);
message_(_, _, _) -> false.

arrived_(Pid, P, {M, F, A}, Args, T, S) ->
    {From, What, S1} = sender_(F, Args, Pid, P, T, S),
    {Id, S2} = number_({process, M}, S1),
    {Call, S3} = begin_call_(From, Id, fun() -> What end, T, S2),
    _ = A,
    {P#p{group = M}, {Call, Id}, {Call, Id}, S3}.

sender_(init, _, _, #p{by = By}, _, S) -> {none_(By), "starts", S};
sender_(handle_call, [Msg, {From, _} = Tag | _], _, _, T, S) ->
    {By, S1} = asker_(Tag, From, T, S),
    {By, brief_(Msg, S), S1};
sender_(_, [Msg | _], Pid, _, _, S = #s{waiting = W}) ->
    Queue = maps:get(Pid, W, []),
    case lists:keytake(Msg, 1, Queue) of
        {value, {_, By, _}, Rest} -> {By, brief_(Msg, S), S#s{waiting = case Rest of [] -> maps:remove(Pid, W); _ -> W#{Pid => Rest} end}};
        false -> {{null, -1}, brief_(Msg, S), S}
    end;
sender_(_, _, _, _, _, S) -> {{null, -1}, "", S}.

behind_(Key, S = #s{behind = B}) ->
    case B of
        #{Key := {By, _}} -> {By, S#s{behind = maps:remove(Key, B)}};
        _ -> {{null, -1}, S}
    end.

%% A large question isn't among the messages we hear. But whoever asks waits for the answer, so where they were when the
%% question arrived is where they asked it.
asker_(Tag, From, T, S) ->
    case behind_({asked_, Tag}, S) of
        {{null, -1}, S1} -> {case was_in_(From, T, S1) of unsure_ -> {null, -1}; Top -> Top end, S1};
        Found -> Found
    end.
%% What a process did reaches us in order. So we're only sure if we've heard something later from them, or everything.
was_in_(Pid, T, S) ->
    case (process_(Pid, S))#p.was of
        [{Last, _} | _] = Was when Last > T; S#s.all_in -> case [Top || {At, Top} <- Was, At =< T] of [Top | _] -> Top; [] -> {null, -1} end;
        _ -> unsure_
    end.

none_(none) -> {null, -1};
none_(X) -> X.
top_(#p{stack = [{_, Id, Call, _, _, _} | _]}) -> {Call, Id};
top_(#p{open = none, by = By}) -> none_(By);
top_(#p{open = O}) -> O.

begin_call_({Up, By}, Id, What, T, S = #s{used = Used}) ->
    Key = {By, Id},
    case maps:get(Key, Used, 0) of
        N when N < ?BURST ->
            C = S#s.count + 1,
            {C, write_(["[\"step\",\"calls\",", num_(C), $,, num_(Id), $,, or_null_(Up), $,, num_(By), $,, at_(T, S), ",\"\",", str_(What()), "]"],
                      S#s{count = C, used = Used#{Key => N + 1}})};
        N -> {null, S#s{used = Used#{Key => N + 1}, missed = more_(Key, 1, S#s.missed)}}
    end.

end_call_(null, _, _, _, _, S) -> S;
end_call_(Call, Id, How, What, T, S) ->
    write_(["[\"step\",\"", How, "\",", num_(Call), $,, num_(Id), ",null,-1,", at_(T, S), ",\"\",", str_(What), "]"], S).

close_(P = #p{stack = [{_, Id, Call, _, _, Message} | Rest]}, T, S) ->
    {P#p{stack = Rest}, end_message_(Message, T, end_call_(Call, Id, <<"gives back">>, "", T, S))}.
end_message_(none, _, S) -> S;
end_message_({Call, Id}, T, S) -> end_call_(Call, Id, <<"gives back">>, "", T, S).

ended_(Pid, Mfa, How, V, T, S) ->
    P = process_(Pid, S),
    case lists:keymember(Mfa, 1, P#p.stack) of
        false -> S;
        true -> ended_(Pid, P, Mfa, How, V, T, S)
    end.
ended_(Pid, P = #p{stack = [{Mfa, Id, Call, _, _, Message} | Rest]}, Mfa, How, V, T, S) ->
    What = case Call of null -> ""; _ -> brief_(V, S) end,
    S1 = end_message_(Message, T, end_call_(Call, Id, How, What, T, S)),
    keep_(Pid, P#p{stack = Rest}, too_large_(Mfa, V, S1));
ended_(Pid, P, Mfa, How, V, T, S) ->
    {P1, S1} = close_(P, T, S),
    ended_(Pid, P1, Mfa, How, V, T, S1).

%% Control is back in To. Functions that don't report their own ending are over if To had called them.
back_in_(Pid, To, T, S) ->
    P = process_(Pid, S),
    {Over, _} = lists:splitwith(fun({_, _, _, _, E, _}) -> E =:= tail end, P#p.stack),
    case [1 || {_, _, _, From, _, _} <- Over, From =:= To] of
        [] when To =:= undefined, Over =/= [] -> close_n_(Pid, P, length(Over), T, S);
        [] -> S;
        _ -> close_n_(Pid, P, last_from_(Over, To, 1, 0), T, S)
    end.
last_from_([], _, _, Best) -> Best;
last_from_([{_, _, _, To, _, _} | R], To, N, 0) -> last_from_(R, To, N + 1, N);
last_from_([_ | R], To, N, Best) -> last_from_(R, To, N + 1, Best).
close_n_(Pid, P, 0, _, S) -> keep_(Pid, P, S);
close_n_(Pid, P, N, T, S) -> {P1, S1} = close_(P, T, S), close_n_(Pid, P1, N - 1, T, S1).

%% ── processes: who started them, and what they send each other ──
born_(Pid, Mfa, T, S0) ->
    {Top, S} = behind_({born_, Pid}, S0),
    Up = case Top of {null, -1} -> none; X -> X end,
    P = #p{by = Up},
    case origin_(Mfa) of
        {M, F, A} ->
            case S#s.mods of
                #{M := Rel} when Rel =/= false ->
                    {Id, S1} = number_({process, {M, F, A}}, S),
                    {Call, S2} = begin_call_(none_(Up), Id, fun() -> "starts" end, T, S1),
                    keep_(Pid, P#p{group = {M, F, A}, open = {Call, Id}}, S2);
                _ -> later_(Pid, P, S)
            end;
        _ -> later_(Pid, P, S)
    end.
later_(_, #p{by = none}, S) -> S;
later_(Pid, P, S) -> keep_(Pid, P, S).

origin_({erlang, apply, [F, _]}) when is_function(F) ->
    {_, M} = erlang:fun_info(F, module), {_, N} = erlang:fun_info(F, name), {_, A} = erlang:fun_info(F, arity), plain_({M, N, A});
origin_({M, F, A}) when is_list(A) -> plain_({M, F, length(A)});
origin_({M, F, A}) when is_integer(A) -> plain_({M, F, A});
origin_(_) -> none.

died_(Pid, Why, T, S) ->
    case S#s.pids of
        #{Pid := P} ->
            {_, S1} = close_all_(P, T, S),
            S2 = case P#p.open of
                none -> S1;
                {Call, Id} when Why =:= normal; Why =:= shutdown -> end_call_(Call, Id, <<"gives back">>, "ends", T, S1);
                {Call, Id} -> end_call_(Call, Id, <<"fails">>, brief_(Why, S), T, S1)
            end,
            S2#s{pids = maps:remove(Pid, S2#s.pids), waiting = maps:remove(Pid, S2#s.waiting)};
        _ -> S
    end.
close_all_(P = #p{stack = []}, _, S) -> {P, S};
close_all_(P, T, S) -> {P1, S1} = close_(P, T, S), close_all_(P1, T, S1).

sent_(Pid, Msg, To, _, S) when tuple_size(Msg) =:= 3, element(1, Msg) =:= '$gen_call' ->
    By = top_(process_(Pid, S)),
    S1 = case where_(To) of undefined -> S; There -> known_({asked_, element(2, Msg)}, There, By, S) end,
    case By of {null, -1} -> idle_(Pid, S1); _ -> S1 end;
sent_(Pid, Msg, To, T, S) ->
    case top_(process_(Pid, S)) of
        {null, -1} -> idle_(Pid, S);
        By ->
            case where_(To) of
                undefined -> S;
                There -> deliver_(process_(There, S), There, By, Msg, T, S)
            end
    end.

%% This message has nothing to do with your code. If there's a flood of those, stop listening to who sends them. Only then:
%% a process may be about to run your code (a script is compiled by the one that runs it), and we'd notice too late.
idle_(Pid, S0) ->
    S = S0#s{idle = S0#s.idle + 1},
    case S#s.pids of
        #{Pid := #p{quiet = muted_}} -> S;
        #{Pid := P = #p{quiet = Q}} when Q >= 40, S#s.idle > ?BUSY -> mute_(S, Pid), keep_(Pid, P#p{quiet = muted_}, S);
        #{Pid := P = #p{quiet = Q}} -> keep_(Pid, P#p{quiet = Q + 1}, S);
        _ -> quiet_(Pid, S)
    end.
quiet_(Pid, S) when map_size(S#s.pids) < 20000 -> keep_(Pid, #p{quiet = 1}, S);
quiet_(_, S) -> S.

where_(P) when is_pid(P), node(P) =:= node() -> P;
where_(N) when is_atom(N) -> whereis(N);
where_({N, Node}) when is_atom(N), Node =:= node() -> whereis(N);
where_(_) -> undefined.

deliver_(#p{group = {_, _, _}, open = {_, Id}}, _, By, Msg, T, S) ->    % a process with a loop of its own
    {Call, S1} = begin_call_(By, Id, fun() -> brief_(Msg, S) end, T, S),
    end_call_(Call, Id, <<"gives back">>, "", T, S1);
deliver_(_, There, By, Msg, _, S = #s{waiting = W}) when map_size(W) < 2000 ->
    M = case Msg of {'$gen_cast', X} -> X; _ -> Msg end,
    Queue = maps:get(There, W, []),
    case length(Queue) < 100 of
        true -> came_(There, {told_, M}, S#s{waiting = W#{There => Queue ++ [{M, By, erlang:monotonic_time(millisecond)}]}});
        false -> S#s{behind = (S#s.behind)#{{full_, There} => {none, erlang:monotonic_time(millisecond)}}}
    end;
deliver_(_, _, _, _, _, S) -> S.

%% ── functions that turn out to be too much ──
too_large_(_, none, S) -> S;
too_large_(Mfa, V, S) ->
    case S#s.fns of
        #{Mfa := {L, N, How}} when How =/= name ->
            case pieces_(V, ?LARGE) of
                0 -> function_(S, Mfa, spec_(name, 0)), S#s{fns = (S#s.fns)#{Mfa => {L, N, name}}};
                _ -> S
            end;
        _ -> S
    end.

pieces_(_, 0) -> 0;
pieces_([H | T], N) -> pieces_(T, pieces_(H, N - 1));
pieces_(T, N) when is_tuple(T) -> pieces_(tuple_to_list(T), N - 1);
pieces_(M, N) when is_map(M), map_size(M) > 1000 -> _ = N, 0;
pieces_(M, N) when is_map(M) -> pieces_(maps:to_list(M), N - 1);
pieces_(_, N) -> N - 1.

too_deep_(Mfa, Stack, S) ->           % it goes on and on without ending, through other modules maybe
    case S#s.fns of
        #{Mfa := {L, N, all}} when length(Stack) > 60 ->
            case length([1 || {K, _, _, _, _, _} <- Stack, K =:= Mfa]) > 40 of
                true -> function_(S, Mfa, spec_(no_ending_, 0)), S#s{fns = (S#s.fns)#{Mfa => {L, N, no_ending_}}};
                false -> S
            end;
        _ -> S
    end.

%% ── writing ──
number_(Key, S = #s{said = Said}) ->
    case Said of
        #{Key := Id} -> {Id, S};
        _ ->
            Id = map_size(Said),
            {Rel, Line, Name} = place_(Key, S),
            {Id, write_(["[\"fn\",", num_(Id), $,, str_(Rel), $,, num_(Line), $,, str_(Name), "]"], S#s{said = Said#{Key => Id}})}
    end.

place_({process, {M, F, A}}, S) -> {Rel, Line, _} = place_({M, F, A}, S), {Rel, Line, [module_name_(M), $., atom_to_list(F), " process"]};
place_({process, M}, S) ->
    Line = case S#s.fns of #{{M, init, 1} := {L, _, _}} -> L; _ -> 1 end,
    {maps:get(M, S#s.mods, ""), Line, [module_name_(M), " process"]};
place_(Mfa = {M, F, _}, S) ->
    Line = case S#s.fns of #{Mfa := {L, _, _}} -> L; _ -> 1 end,
    {maps:get(M, S#s.mods, ""), Line, [module_name_(M), $., atom_to_list(F), "()"]}.

module_name_(M) ->
    case atom_to_list(M) of
        "Elixir." ++ N -> N;
        N -> case is_script_(M) of true -> binary_to_list(hd(binary:split(atom_to_binary(M), <<"__escript__">>))); false -> N end
    end.

write_(Line, S = #s{out = undefined}) -> write_(Line, start_log_(S));
write_(Line, S = #s{buffer = B, size = N}) -> S#s{buffer = [B, Line, $\n], size = N + 100}.

start_log_(S) ->
    Pid = os:getpid(),
    Name = filename:join(S#s.dir, Pid ++ "-" ++ integer_to_list(erlang:system_time(millisecond)) ++ ".log"),
    {ok, Fd} = file:open(Name, [append, raw, binary]),
    file:change_mode(Name, 8#600),
    Lang = case code:where_is_file("elixir.beam") of non_existing -> "Erlang"; _ -> "Elixir" end,
    S#s{out = Fd, lang = Lang, buffer = [["[\"hello\",", Pid, ",0,\"", Lang, "\",", str_(command_()), "]\n"]], size = 1}.

flush_(S = #s{size = 0}) -> S;
flush_(S = #s{out = Out, buffer = B}) -> file:write(Out, B), S#s{buffer = [], size = 0}.

command_() ->
    case [A || A <- init:get_plain_arguments(), A =/= "--"] of
        [] -> "erl";
        [Name | Args] -> lists:sublist(lists:flatten(lists:join(" ", [filename:basename(Name) | Args])), 200)
    end.

num_(N) -> integer_to_list(N).
or_null_(null) -> "null";
or_null_(N) -> num_(N).
at_(T, #s{offset = O}) -> float_to_list((T + O) / erlang:convert_time_unit(1, second, native), [{decimals, 6}]).

str_(T) ->
    L = case unicode:characters_to_list(T) of X when is_list(X) -> X; _ -> "?" end,
    [$", [esc_(C) || C <- L], $"].
esc_($") -> "\\\"";
esc_($\\) -> "\\\\";
esc_(C) when C >= 32, C < 127 -> C;
esc_(C) when C < 65536 -> hex_(C);
esc_(C) -> D = C - 65536, [hex_(55296 + (D bsr 10)), hex_(56320 + (D band 1023))].
hex_(N) -> ["\\u", tl(integer_to_list(65536 + N, 16))].

%% ── describing a value: only its built-in shape is looked at, never Inspect or String.Chars ──
given_(_, none, _) -> "";
given_({_, F, A}, [Msg | _], S) when F =:= handle_call, A =:= 3; F =:= handle_cast, A =:= 2; F =:= handle_info, A =:= 2; F =:= handle_continue, A =:= 2 ->
    brief_(Msg, S);                   % what the process was told, without everything it knows
given_(Mfa, Args, S) ->
    Names = case S#s.fns of #{Mfa := {_, N, _}} -> N; _ -> [] end,
    Said = pair_(Names, lists:sublist(Args, 5), S),
    lists:join(", ", Said ++ [[8230] || length(Args) > 5]).

pair_([N | Ns], [A | As], S) -> [case N of "" -> nameless_(A, S); _ -> [N, $=, named_(N, A, S)] end | pair_(Ns, As, S)];
pair_([], [A | As], S) -> [unnamed_(A, S) | pair_([], As, S)];
pair_(_, [], _) -> [].

%% We don't know what this one is called, so it could be a password.
unnamed_(long_list_, _) -> "a long list";
unnamed_(A, S) when is_binary(A) -> _ = S, "text";
unnamed_(A, S) when is_list(A), A =/= [] -> _ = S, ["list of ", len_(A)];
unnamed_(A, S) -> brief_(A, S).
nameless_(A, S) -> brief_(A, S).

named_(N, V, S) -> named_(N, V, true, S).
named_(N, V, Deep, S) ->
    case secret_(N) andalso V =/= nil andalso V =/= undefined of true -> [8226, 8226, 8226]; false -> brief_(V, Deep, S) end.

secret_(N) when is_atom(N) -> secret_(atom_to_list(N));
secret_(N) when is_binary(N), byte_size(N) < 60 -> secret_(binary_to_list(N));
secret_(N) when is_list(N) ->
    L = [if C >= $A, C =< $Z -> C + 32; C > 255 -> $?; true -> C end || C <- N],
    lists:any(fun(W) -> binary:match(list_to_binary(L), list_to_binary(W)) =/= nomatch end,
        ["passw", "passphrase", "secret", "token", "apikey", "api_key", "privatekey", "private_key", "credential", "cookie", "sessionid", "session_id", "authorization"])
        orelse ends_(L, "pass") orelse ends_(L, "passwd") orelse ends_(L, "auth");
secret_(_) -> false.
ends_(L, W) -> lists:suffix(W, L).

brief_(V, S) -> try brief_(V, true, S) catch _:_ -> "?" end.
brief_(long_list_, _, _) -> "a long list";
brief_(V, _, #s{lang = L}) when is_atom(V) ->
    case {atom_to_list(V), L} of
        {"Elixir." ++ N, _} -> N;
        {N, "Elixir"} when N =/= "nil", N =/= "true", N =/= "false" -> [$:, N];
        {N, _} -> N
    end;
brief_(V, _, _) when is_integer(V), V > -1000000000000000000000, V < 1000000000000000000000 -> integer_to_list(V);
brief_(V, _, _) when is_integer(V) -> "a very large number";
brief_(V, _, _) when is_float(V) -> float_to_list(V, [short]);
brief_(V, _, _) when is_binary(V) ->
    Start = binary:part(V, 0, min(byte_size(V), 112)),
    case unicode:characters_to_list(Start) of
        L when is_list(L) -> quoted_(L, byte_size(V) > 112);
        {incomplete, L, _} when byte_size(V) > 112 -> quoted_(L, true);
        _ -> [integer_to_list(byte_size(V)), " bytes"]
    end;
brief_(V, _, _) when is_bitstring(V) -> "bits";
brief_(V, _, _) when is_pid(V) -> "process";
brief_(V, _, _) when is_reference(V) -> "reference";
brief_(V, _, _) when is_port(V) -> "port";
brief_(V, _, _) when is_function(V) -> "function";
brief_([], _, _) -> "[]";
brief_(V, Deep, S) when is_list(V) ->
    case first_(V, 28, []) of
        {Some, More} when is_list(Some) ->
            case lists:all(fun(C) -> is_integer(C) andalso (C >= 32 andalso C < 127 orelse C =:= $\n) end, Some) of
                true when length(Some) > 1 -> quoted_(Some, More);
                _ when not Deep -> ["list of ", len_(V)];
                _ -> [$[, lists:join(", ", [item_(X, S) || X <- lists:sublist(Some, 3)]), rest_(V, 3), $]]
            end;
        _ -> "list"
    end;
brief_(V, Deep, S) when is_tuple(V) ->
    case tuple_to_list(V) of
        [K | T] when T =/= [], is_atom(K) ->
            case secret_(K) of
                true -> [${, brief_(K, S), ", ", 8226, 8226, 8226, $}];
                false when Deep -> [${, lists:join(", ", [brief_(X, false, S) || X <- lists:sublist([K | T], 4)]), [", " ++ [8230] || length(T) > 3], $}];
                false -> [${, brief_(K, S), ", ", 8230, $}]
            end;
        L when Deep -> [${, lists:join(", ", [brief_(X, false, S) || X <- lists:sublist(L, 4)]), [", " ++ [8230] || length(L) > 4], $}];
        L -> ["tuple of ", num_(length(L))]
    end;
brief_(V = #{'__struct__' := N}, Deep, S) when is_atom(N) ->
    Fields = [[atom_to_list(K), "=", named_(K, X, false, S)] || {K, X} <- maps:to_list(V), is_atom(K), K =/= '__struct__',
              is_number(X) orelse is_binary(X) orelse (is_atom(X) andalso X =/= nil), hd(atom_to_list(K)) =/= $_],
    [module_name_(N), case Fields of [_ | _] when Deep -> [$(, lists:join(", ", lists:sublist(Fields, 3)), $)]; _ -> "" end];
brief_(V, false, _) when is_map(V) -> [${, num_(map_size(V)), " keys}"];
brief_(V, _, S) when is_map(V), map_size(V) < 1000 ->
    Some = lists:sublist(maps:to_list(V), 3),
    [${, lists:join(", ", [[key_(K, S), ": ", named_(K, X, false, S)] || {K, X} <- Some]), [[", ", 8230, $\s, num_(map_size(V)), " keys"] || map_size(V) > 3], $}];
brief_(V, _, _) when is_map(V) -> [${, num_(map_size(V)), " keys}"];
brief_(_, _, _) -> "?".

item_({K, V}, S) when is_atom(K) -> [atom_to_list(K), ": ", named_(K, V, false, S)];
item_(X, S) -> brief_(X, false, S).
key_(K, _) when is_atom(K) -> atom_to_list(K);
key_(K, _) when is_binary(K), byte_size(K) < 40 -> K;
key_(K, S) -> brief_(K, false, S).
quoted_(L, More) -> [$", lists:sublist(L, 27), case More orelse length(L) > 28 of true -> [8230]; false -> lists:nthtail(min(27, length(L)), L) end, $"].
first_(L, 0, Acc) -> {lists:reverse(Acc), L =/= []};
first_([H | T], N, Acc) -> first_(T, N - 1, [H | Acc]);
first_([], _, Acc) -> {lists:reverse(Acc), false};
first_(_, _, _) -> improper_.
rest_(L, N) -> case count_(L, 0) of C when C > N, C < 1000 -> [", ", 8230, $\s, num_(C), " in all"]; C when C > N -> [", ", 8230]; _ -> "" end.
len_(L) -> case count_(L, 0) of 1000 -> "over 1000"; N -> num_(N) end.
count_([_ | T], N) when N < 1000 -> count_(T, N + 1);
count_(_, N) -> N.
