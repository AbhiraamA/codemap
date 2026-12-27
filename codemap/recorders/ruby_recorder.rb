if ENV["CODEMAP_LIVE"] && !defined?($codemap_on)
  $codemap_on = true
  require "json"
  require "monitor"
  require "socket"
  module CodemapAgent
    DIR = ENV["CODEMAP_LIVE"]; ROOT = ENV["CODEMAP_ROOT"].chomp("/") + "/"; SKIP = ENV["CODEMAP_SKIP"].split(",")
    SECRET = /pass(word|wd|phrase)?$|passw|secret|token|api_?key|private_?key|credential|auth(orization)?$|cookie|session_?id/i
    @fns = {}; @paths = {}; @used = Hash.new(0); @missed = Hash.new(0); @window = 0.0; @slow = 0.0; @next = 0
    @lock = Monitor.new
    # Asked this way, a program's own `class`, `name` or `to_s` is never run.
    CLASS = Object.instance_method(:class); NAME = Module.instance_method(:name); SINGLE = Module.instance_method(:singleton_class?)
    class << self
      def write(*what)
        @lock.synchronize do
          if @pid != Process.pid
            @pid = Process.pid; @fns = {}
            @out = File.open(File.join(DIR, "#{@pid}-#{(Time.now.to_f * 1000).to_i}.log"), "a", 0600); @out.sync = true
            write("hello", @pid, Process.ppid, "Ruby", ([$0] + ARGV).join(" ")[0, 200])
          end
          @out.write(JSON.generate(what) + "\n")
        end
      rescue StandardError
        nil
      end

      def rel(path)
        @paths.fetch(path) do
          full = (File.realpath(path) rescue path)
          r = full.start_with?(ROOT) ? full[ROOT.size..-1] : nil
          r = nil if r && r.split("/")[0..-2].any? { |d| SKIP.include?(d) }
          @paths[path] = r
        end
      end

      def brief(v, name = "", deep = true)
        return "•••" if name =~ SECRET && !nil.equal?(v)
        case v
        when nil then "nil"
        when Integer, Float, true, false, Symbol then v.inspect[0, 24]
        when String then (v.size > 28 ? v[0, 27] + "…" : v).scrub("?").dump
        when Array then !deep ? "[#{v.size} items]" : "[" + v.first(3).map { |x| brief(x, "", false) }.join(", ") + (v.size > 3 ? ", … #{v.size} in all" : "") + "]"
        when Hash then !deep ? "{#{v.size} keys}" : "{" + v.first(3).map { |k, x| k = Symbol === k || String === k ? k.to_s : brief(k, "", false); "#{k}: #{brief(x, k, false)}" }.join(", ") + (v.size > 3 ? ", … #{v.size} keys" : "") + "}"
        else class_name(CLASS.bind(v).call)
        end
      rescue StandardError
        "?"
      end

      def class_name(c)
        NAME.bind(c).call.to_s
      end

      def owner_name(tp)
        owner = tp.defined_class
        return class_name(owner) unless SINGLE.bind(owner).call
        me = tp.self                                   # `def self.x`: it belongs to the class itself
        class_name(Module === me ? me : CLASS.bind(me).call)
      end

      def tick(now)
        @window = now; @used.clear
        missed, @missed = @missed, Hash.new(0)
        missed.each { |(a, b), n| write("count", a, b, n) }
        @slow = (File.read(File.join(DIR, "speed")).to_f rescue 0.0)
      end

      def called(tp)
        rel = rel(tp.path) or return
        stack = (Thread.current.thread_variable_get(:codemap) || Thread.current.thread_variable_set(:codemap, []))
        now = Time.now.to_f
        tick(now) if now - @window > 0.1
        owner = owner_name(tp)
        name = (owner == "Object" ? "" : "#{owner}.") + "#{tp.method_id}()"
        key = [rel, tp.lineno, name]
        id = @fns[key]
        unless id
          write("noop") if @pid != Process.pid
          id = @fns[key] = @fns.size
          write("fn", id, *key)
        end
        top = stack.last; by = top ? top[1] : -1
        call = nil
        if (@used[[by, id]] += 1) <= 25 || @slow > 0
          call = (@next += 1)
          b = tp.binding
          args = tp.parameters.map { |_, n| "#{n}=#{brief(b.local_variable_get(n), n.to_s)}" if n && b.local_variable_defined?(n) }.compact
          write("step", "calls", call, id, top && top[0], by, now, Thread.current.name || (Thread.current == Thread.main ? "MainThread" : "thread"), args.first(5).join(", "))
        else
          @missed[[by, id]] += 1
        end
        stack.push([call, id])
        sleep(@slow) if @slow > 0
      rescue StandardError
        nil
      end

      def left(tp)
        rel(tp.path) or return
        stack = Thread.current.thread_variable_get(:codemap) or return
        call, id = stack.pop
        return unless call
        failed = $! && tp.return_value.nil? && $!.backtrace_locations&.first&.path == tp.path
        write("step", failed ? "fails" : "gives back", call, id, nil, -1, Time.now.to_f, "", failed ? class_name(CLASS.bind($!).call) : brief(tp.return_value))
        sleep(@slow) if @slow > 0
      rescue StandardError
        nil
      end

      def reach(host, port, label)
        top = (Thread.current.thread_variable_get(:codemap) || []).last
        write("out", top[0], top[1], host.to_s, port.to_i, label, Time.now.to_f) if top
      rescue StandardError
        nil
      end
    end
  end
  TracePoint.new(:call) { |tp| CodemapAgent.called(tp) }.enable
  TracePoint.new(:return) { |tp| CodemapAgent.left(tp) }.enable
  module CodemapListen
    def initialize(*a)
      super
      begin; CodemapAgent.write("listen", local_address.ip_port); rescue StandardError; nil; end
    end
  end
  TCPServer.prepend(CodemapListen)
  TracePoint.new(:end) { |tp|
    if (CodemapAgent.class_name(tp.self) rescue nil) == "Net::HTTP"
      tp.disable
      Net::HTTP.prepend(Module.new { def request(req, *a, &b)
        CodemapAgent.reach(address, port, "#{req.method} #{req.path.split("?")[0]}") if started?
        super
      end })
    end
  }.enable
  at_exit { CodemapAgent.tick(Time.now.to_f); CodemapAgent.write("bye") }
end
