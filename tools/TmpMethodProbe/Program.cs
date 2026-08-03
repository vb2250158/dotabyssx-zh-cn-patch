using System.Reflection;
using Il2CppTMPro;

BindingFlags flags =
    BindingFlags.Instance |
    BindingFlags.Public |
    BindingFlags.NonPublic |
    BindingFlags.DeclaredOnly;

Type[] types =
{
    typeof(TMP_Text),
    typeof(TextMeshProUGUI),
    typeof(TextMeshPro),
};

foreach (Type type in types)
{
    Console.WriteLine($"## {type.FullName}");
    foreach (MethodInfo method in type
                 .GetMethods(flags)
                 .OrderBy(method => method.Name)
                 .ThenBy(method => method.GetParameters().Length))
    {
        string parameters = string.Join(
            ", ",
            method.GetParameters().Select(parameter => $"{parameter.ParameterType.Name} {parameter.Name}"));
        Console.WriteLine($"{method.Attributes} {method.ReturnType.Name} {method.Name}({parameters})");
    }
}
