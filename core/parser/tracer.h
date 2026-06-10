#ifndef TRACER_H
#define TRACER_H

#include <iostream>
#include <string>
#include <vector>
#include <sstream>
#include <map>

struct Variable {
    std::string name;
    std::string type;
    void* address;
    bool isPointer;
};

struct Scope {
    std::string functionName;
    void* thisPtr; // For methods
    std::vector<Variable> variables;
};

class TraceManager {
private:
    std::vector<std::string> steps;
    std::vector<Scope> scopeStack;
    int stepCount = 0;

    TraceManager() {}

public:
    static TraceManager& getInstance() {
        static TraceManager instance;
        return instance;
    }

    void logEntry(const std::string& funcName, void* thisPtr = nullptr) {
        Scope s;
        s.functionName = funcName;
        s.thisPtr = thisPtr;
        scopeStack.push_back(s);

        std::stringstream ss;
        ss << "{\"step\": " << stepCount++ << ", \"type\": \"entry\", \"function\": \"" << funcName << "\"";
        if (thisPtr) {
            ss << ", \"this_addr\": \"" << (unsigned long long)thisPtr << "\"";
        }
        ss << "}";
        steps.push_back(ss.str());
    }

    void logExit() {
        if (!scopeStack.empty()) {
            std::string func = scopeStack.back().functionName;
            scopeStack.pop_back();
            std::stringstream ss;
            ss << "{\"step\": " << stepCount++ << ", \"type\": \"exit\", \"function\": \"" << func << "\"}";
            steps.push_back(ss.str());
        }
    }

    void registerVar(const std::string& name, const std::string& type, void* addr, bool isPointer) {
        if (!scopeStack.empty()) {
            Variable v = {name, type, addr, isPointer};
            scopeStack.back().variables.push_back(v);
        }
    }

    // Called on every line to snapshot state
    void logLine(int line) {
        if (scopeStack.empty()) return;
        
        std::stringstream ss;
        ss << "{\"step\": " << stepCount++ << ", \"type\": \"line\", \"line\": " << line;
        ss << ", \"scope\": \"" << scopeStack.back().functionName << "\"";
        if (scopeStack.back().thisPtr) {
            ss << ", \"this_addr\": \"" << (unsigned long long)scopeStack.back().thisPtr << "\"";
        }

        ss << ", \"variables\": [";
        bool first = true;
        for (const auto& var : scopeStack.back().variables) {
            if (!first) ss << ", ";
            ss << "{\"name\": \"" << var.name << "\", \"type\": \"" << var.type << "\", \"addr\": \"" << (unsigned long long)var.address << "\", ";
            if (var.isPointer) {
                // For pointers, we just print the address it points to
                void** ptr = (void**)var.address;
                ss << "\"value\": \"" << (unsigned long long)(*ptr) << "\"}";
            } else {
                // For primitives, we'll just read it as int for this basic academic tracer,
                // or if it's a string, we'd do something else. To keep it safe and not crash,
                // we assume int if it's not a pointer.
                int* val = (int*)var.address;
                ss << "\"value\": \"" << *val << "\"}";
            }
            first = false;
        }
        ss << "]}";
        steps.push_back(ss.str());
    }

    void logEvent(const std::string& type, const std::string& details) {
        std::stringstream ss;
        ss << "{\"step\": " << stepCount++ << ", \"type\": \"" << type << "\", " << details << "}";
        steps.push_back(ss.str());
    }

    void dumpJson() {
        std::cout << "===CLARITY_TRACE_START===" << std::endl;
        std::cout << "[" << std::endl;
        for (size_t i = 0; i < steps.size(); ++i) {
            std::cout << "    " << steps[i];
            if (i < steps.size() - 1) std::cout << ",";
            std::cout << std::endl;
        }
        std::cout << "]" << std::endl;
        std::cout << "===CLARITY_TRACE_END===" << std::endl;
    }
};

// Instrumentation Macros
#define TRACE_ENTRY(func) TraceManager::getInstance().logEntry(func)
#define TRACE_METHOD_ENTRY(func, this_ptr) TraceManager::getInstance().logEntry(func, (void*)(this_ptr))
#define TRACE_EXIT() TraceManager::getInstance().logExit()
#define TRACE_LINE(line) TraceManager::getInstance().logLine(line)
#define TRACE_REGISTER_VAR(name, type, addr, isPointer) TraceManager::getInstance().registerVar(name, type, (void*)(addr), isPointer)
#define TRACE_HEAP_ALLOC(className, addr) TraceManager::getInstance().logEvent("heap_alloc", "\"class\": \"" + std::string(className) + "\", \"addr\": \"" + std::to_string((unsigned long long)(addr)) + "\"")
#define TRACE_HEAP_FREE(addr) TraceManager::getInstance().logEvent("heap_free", "\"addr\": \"" + std::to_string((unsigned long long)(addr)) + "\"")

#define TRACE_DUMP() TraceManager::getInstance().dumpJson()

#endif // TRACER_H
